FROM python:3.13-slim
WORKDIR /app
COPY --chown=65532:65532 requirements-hosted.txt ./
RUN pip install --no-cache-dir -r requirements-hosted.txt
COPY --chown=65532:65532 accounts.py campaign_setup.py connector.py connector_workspace.py contact_lists.py workspace_data.py reports.py integrations.py app.py hosted.py pipeline.py providers.py index.html landing.html workspace.js app.js theme.js style.css google-g.png ./
COPY --chown=65532:65532 brand/ ./brand/
COPY --chown=65532:65532 privacy.html terms.html ./
COPY --chown=65532:65532 mailbox_verifier.py backup.py email_styles.py ./
COPY --chown=65532:65532 vendor/ ./vendor/
COPY --chown=65532:65532 leadengine/ ./leadengine/
COPY --chown=65532:65532 mail_transport.py onboarding.py billing.py payments.py lead_import.py leadengine_adapter.py leadengine_fetch.py ./
ENV PYTHONDONTWRITEBYTECODE=1 SALES_PORT=8000 LOOP_DATA=/data
RUN mkdir -p /data && chown 65532:65532 /data
USER 65532:65532
EXPOSE 8000
CMD ["python", "hosted.py"]
