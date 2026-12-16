"""Validate the same sheet and workspace again before inserting any drafts."""
import base64
import csv
import hashlib
import hmac
import io
import json
import re
import zipfile

import campaign_setup
import pipeline

FIELDS = {'email': 'Work email', 'name': 'Name', 'company': 'Company',
          'role': 'Job title', 'signal': 'Research note'}


def excel(data):
    from openpyxl import load_workbook
    from openpyxl.xml import DEFUSEDXML
    if not DEFUSEDXML:
        raise ValueError('Excel support requires defusedxml. Use CSV for now.')
    with zipfile.ZipFile(data) as archive:
        if len(archive.filelist) > 500 or sum(f.file_size for f in archive.filelist) > 12000000:
            raise ValueError('This workbook is too large. Export just the contact sheet as CSV.')
    book = load_workbook(data, read_only=True, keep_links=False)
    try:
        sheet = book.worksheets[0]
        if (sheet.max_column or 0) > 80 or (sheet.max_row or 0) > 1001:
            raise ValueError('Use up to 80 columns and 1,000 contacts.')
        sheet.reset_dimensions()
        for number, cells in enumerate(sheet.iter_rows(), 1):
            if any(c.data_type in ('f', 'e') for c in cells):
                raise ValueError(f'Row {number} contains a formula or error. Paste values only.')
            yield [str(c.value) if c.value is not None else '' for c in cells]
    finally:
        book.close()


def parse(data):
    try:
        raw = base64.b64decode(data['file'], validate=True)
        if len(raw) > 2097152:
            raise ValueError('Choose a file under 2 MB.')
        if data['format'] == 'xlsx':
            rows = excel(io.BytesIO(raw))
        elif data['format'] == 'csv':
            stream = io.StringIO(raw.decode('utf-8-sig'), newline='')
            header = stream.readline()
            stream.seek(0)
            rows = csv.reader(stream, delimiter=max(',;\t', key=header.count), strict=True)
        else:
            raise ValueError('Choose a CSV or XLSX file.')
        table = []
        for n, row in enumerate(rows, 1):
            if n > 1001 or len(row) > 80:
                raise ValueError('Use up to 80 columns and 1,000 contacts.')
            if any(len(v) > 2000 or '\0' in v for v in row):
                raise ValueError(f'Row {n} contains invalid text or a cell longer than 2,000 characters.')
            if n > 1 and any(row[len(table[0]):]):
                raise ValueError(f'Row {n} has extra values. Check your column headers.')
            table.append([v.strip() for v in row])
    except (UnicodeError, csv.Error, zipfile.BadZipFile, KeyError, TypeError, IndexError, OSError) as exc:
        raise ValueError('Cannot read this file. Export a UTF-8 CSV with headers and try again.') from exc
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError('Cannot read this workbook. Export the first sheet as CSV.') from exc
    if len(table) < 2 or not any(table[0]) or not any(map(any, table[1:])):
        raise ValueError('Include column headers and at least one contact.')
    return table


def process(state, table, data, key, commit=False):
    campaign_setup.profile_values(state['profile'])
    mapping = data.get('mapping')
    if not isinstance(mapping, dict) or not mapping.keys() <= FIELDS.keys():
        raise ValueError('Map your columns first.')
    for field, label in FIELDS.items():
        i = mapping.get(field)
        if field in mapping or field in ('email', 'name', 'company'):
            if type(i) is not int or not 0 <= i < len(table[0]):
                raise ValueError(f'Choose a column for {label}.')
    if len(set(mapping.values())) != len(mapping):
        raise ValueError('Use a different column for each field.')
    seen = {pipeline.email_key(p['email']) for p in state['prospects']}
    ready, errors, skipped = [], [], []
    for number, values in enumerate(table[1:], 2):
        if not any(values):
            continue
        row = {k: values[i] if (i := mapping.get(k, len(values))) < len(values) else '' for k in FIELDS}
        email = pipeline.email_key(row['email'])
        if len(email) > 254 or not re.fullmatch(r"[a-z0-9!#$%&'*+/=?^_{}|~-]+(?:\.[a-z0-9!#$%&'*+/=?^_{}|~-]+)*@(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", email):
            errors.append(f'Row {number} needs a valid work email address.')
        elif email in seen or pipeline.suppressed(state,email):
            skipped.append(number)
        elif not row['name'] or not row['company']:
            errors.append(f'Row {number} needs a name and company.')
        else:
            seen.add(email)
            ready.append(dict(row, email=email, source='', email_source='', demo=False, verification='pending'))
    if not ready and not errors:
        errors.append('All contacts already exist. Choose a sheet with new addresses.')
    payload = json.dumps([str(pipeline.database_path()), table, mapping, state['profile'], skipped], sort_keys=True)
    token = hmac.new(key.encode(), payload.encode(), hashlib.sha256).hexdigest()
    if commit:
        if errors or not hmac.compare_digest(token, data.get('token', '')):
            raise ValueError('The sheet or workspace changed. Test the import again.')
        pipeline.add(state, ready)
        pipeline.save(state)
        return {'count': len(ready)}
    return {'count': len(ready), 'skipped': skipped, 'errors': errors, 'token': None if errors else token}
