# Reception cash integration

The `GET /api/integrations/reception/daily-cash` service view is disabled by default and read-only. It returns only the current business date, currency, opening ledger balance, counted cash, variance and timestamps for exactly one closed reconciliation in a configured active cash drawer. It is not a daily total or a live collections report. Open, absent, ambiguous or invalid data returns unavailable. It exposes no notes, bank, payroll or guest details and creates no postings.

The server-only settings are `ACCOUNTING_RECEPTION_CASH_ENABLED`, `ACCOUNTING_RECEPTION_CASH_ACCOUNT_ID` and `ACCOUNTING_RECEPTION_CASH_KEY`. The dedicated key must be distinct from other integration or application secrets. Operations uses its own default-off switch, explicit authorized user IDs, trusted HTTPS URL and matching server-side key. No credentials or account mappings are created here.

Before enabling, complete protected review of the drawer and date semantics, named-user authorization, endpoint exposure, network isolation, secret storage and rotation, and failure behavior with fictional data. Verify the two services agree and keep the flag off until approved. To withdraw the view, disable the flag. Do not commit secrets or expose them to the browser.
