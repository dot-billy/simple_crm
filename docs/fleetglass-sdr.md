# Fleetglass SDR

Open **Fleetglass SDR** at `/fleetglass` as a CRM manager or admin. The queue includes pending reviews, overdue actions, stale prospects, stage counts, and a timeline for each prospect. The dashboard counts unique discoveries and individual events for the other daily metrics in America/New_York. A draft can be approved or rejected without touching Gmail. Sending remains a human action.

## Activation

1. Verify the HAProxy edge certificate for `simple-crm.deltaops.tech`, frontend login, API health and the existing PostgreSQL backup. The homelab ingress forwards requests after TLS termination. Preserve the existing database, namespace and Catalyst intake configuration.
2. Release the tested backend and frontend from the same commit to the existing image repositories. Update the backend, Catalyst worker and frontend image references together in `homelab/apps/simple-crm` in catalyst-gitops. The API startup creates two additive tables. On rollback, restore the prior image references and leave the tables intact.
3. Configure the backend's `FLEETGLASS_MAILBOX` and `FLEETGLASS_CREDENTIAL_FILE` with a separate delegated Google service account restricted to `gmail.readonly`. The companion GitOps change uses keys `mailbox` and `service-account.json` in Secret `fleetglass-gmail-readonly`. Mount it only on the backend. Restart the backend after provisioning or rotating this Secret. The broader legacy email integration is independent.
4. Under **Admin → Service Accounts**, create separate **Fleetglass SDR** and **Fleetglass Chief of Staff** accounts with one key each. Select only `fleetglass:log` for SDR and only `fleetglass:summary` for the digest. Set expiration and rate limits. Store each key privately as `FLEETGLASS_CRM_KEY` in its own bot runtime. Keep values out of shared boards, prompts, source, arguments and logs. Revoke keys from Admin to disconnect.
5. Install `scripts/fleetglass_bot.py` in each bot runtime. Run `python3 fleetglass_bot.py check` and verify the expected scope in each. A successful check only establishes identity. Verify the writer by recording a real approved research event twice using the same payload and checking for the same ID and one row. Verify summary access separately. Check draft counts before enrolling additional drafts. Do not send a message to test the integration.

## SDR routine

For every prospecting action, pass one JSON object via standard input to `python3 fleetglass_bot.py log`. Persist the prospect reference across actions, including when the address becomes known. Persist the event ID across retries, and use a new one for a new action. Keep a pending item until the server confirms its ID. Resolve conflicts before changing identifiers. Avoid private mail bodies and unrelated contact details.

```json
{
  "event_id": "example.research.1",
  "prospect": "example-owner",
  "company": "Example",
  "kind": "researched",
  "note": "Reviewed the company's service list",
  "sources": ["https://example.org/"]
}
```

Accepted bot actions are `discovered`, `researched`, `qualified`, `drafted`, `follow_up`, and `note`. Add `contact` and `email` as known. Research requires at least one public source URL. Drafts require the recipient email plus Gmail's actual `draft_id` and `thread_id`. For an edited draft, log a new event for the revised version. Use `next_step` and an ISO `due` date together for a custom reminder. Keep one active review per prospect. Do not turn a discovery or draft into a send.

The standard playbook suggests reviews 3, 7 and 14 calendar days after a verified send. Use `"playbook": "light"` for 7 and 21 days. A reply replaces the sequence with review of that reply. Staleness starts at seven days since the last verified communication or, before any communication, entry into the current stage. Internal notes never reset it.

## Daily digest routine

Read `python3 fleetglass_bot.py summary` on each run. Report pending and overdue items separately from today's activity. Use `gmail.state` and `gmail.last_success` to flag incomplete verification. If a request fails, report the missing data. Never substitute zero for an unavailable result.

Only enrolled threads are monitored, starting at enrollment time. The monitor checks the configured mailbox, prospect address, message time, Gmail labels and thread before accepting a send. It requires a preceding verified send for a reply and excludes common automated replies. It cannot infer a new unlinked thread, deleted drafts or mail sent from a different alias. If evidence is missing, reconcile in Gmail before interpreting the totals.
