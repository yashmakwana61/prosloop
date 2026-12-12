"""An allowlist for email CSS. Remote resources and active content never pass."""
import re

from bs4 import BeautifulSoup


PROPERTIES = set("""
    color background-color font font-family font-size font-weight font-style line-height
    text-align text-decoration text-transform letter-spacing white-space vertical-align
    padding padding-top padding-right padding-bottom padding-left margin margin-top
    margin-right margin-bottom margin-left width min-width max-width height max-height
    border border-top border-right border-bottom border-left border-width border-style
    border-color border-radius border-collapse border-spacing box-sizing word-break
    overflow-wrap list-style-type display
""".split())
VALUE = re.compile(r"""[A-Za-z0-9#%.,'"/() +-]+""")
FUNCTION = re.compile(r'(?i)([a-z-]+)\s*\(')
SIMPLE = r'(?:(?:[a-zA-Z][\w-]*|[.#][a-zA-Z_][\w-]*)(?:[.#][a-zA-Z_][\w-]*)*)'
SELECTOR = re.compile(SIMPLE + r'(?:\s+(?:>\s*)?' + SIMPLE + r'|\s*>\s*' + SIMPLE + r'){0,4}')
COMMENT = re.compile(r'/\*.*?\*/', re.S)


def declarations(source):
    result = {}
    for item in COMMENT.sub('', source).split(';'):
        name, separator, value = item.partition(':')
        name, value = name.strip().lower(), value.strip()
        if not separator or name not in PROPERTIES or not 0 < len(value) <= 200:
            continue
        if not VALUE.fullmatch(value):
            continue
        if any(fn.lower() not in {'rgb', 'rgba', 'hsl', 'hsla'} for fn in FUNCTION.findall(value)):
            continue
        if value.count('(') != value.count(')'):
            continue
        if name.startswith(('margin','padding','height','width','min-','max-','font-size','line-height','border','letter-spacing')):
            if re.search(r'(^|\s)-\d',value) or any(float(number) > 2000 for number in re.findall(r'\d+(?:\.\d+)?',value)):
                continue
        if name == 'display' and value not in {'block', 'inline', 'inline-block', 'table', 'table-cell', 'table-row'}:
            continue
        result[name] = value
    return result


def declaration_text(values):
    return ';'.join(f'{key}:{value}' for key, value in values.items())


def rules(source):
    # Reject nested rules and at-rules as a whole. A delimiter scan keeps
    # selectors inside unsupported blocks from escaping those blocks.
    depth = 0
    start = 0
    source = COMMENT.sub('', source)
    for match in re.finditer(r'[{}]', source):
        if match[0] == '{':
            if depth == 0:
                selector = source[start:match.start()].strip()
                body_start = match.end()
                nested = False
            else:
                nested = True
            depth += 1
        elif depth:
            depth -= 1
            if depth != 0:
                continue
            start = match.end()
            if nested:
                continue
            selections = [item.strip() for item in selector.split(',')]
            properties = declarations(source[body_start:match.start()])
            if not properties:
                continue
            for item in selections[:20]:
                if len(item) <= 200 and SELECTOR.fullmatch(item):
                    yield item, properties
        else:
            start = match.end()


def stylesheet(source):
    return ''.join(f'{selector}{{{declaration_text(values)}}}'
                   for selector, values in list(rules(source))[:60])


def specificity(selector):
    return (selector.count('#'), selector.count('.'),
            sum(part[0] not in '.#' for part in re.split(r'[\s>]+', selector) if part))


def inline(markup):
    if all(attribute not in markup for attribute in ('<style>', ' class="', ' id="')):
        return markup
    soup = BeautifulSoup(markup, 'html.parser')
    sheets = soup.find_all('style')
    matched = {}
    for index, (selector, values) in enumerate(rules(' '.join(sheet.get_text() for sheet in sheets))):
        rank = specificity(selector), index
        for element in soup.select(selector):
            properties = matched.setdefault(id(element), (element, {}))[1]
            for name, value in values.items():
                if name not in properties or rank >= properties[name][0]:
                    properties[name] = rank, value
    for element, properties in matched.values():
        values = {name: pair[1] for name, pair in properties.items()}
        values.update(declarations(element.get('style', '')))
        element['style'] = declaration_text(values)
    for sheet in sheets:
        sheet.decompose()
    for element in soup.find_all(True):
        element.attrs.pop('class', None)
        element.attrs.pop('id', None)
    return str(soup)
