# Octorate Connect migration (channel_manager)

## Objective

Replace the legacy Octorate XML API (`callApi.php`) used by `channel_manager` with
Octorate Connect (REST/JSON, OAuth2), keeping the current business behavior for the
hotel (Avemar Apart Hotel, Octorate property 616123).

## Problem and why

- The XML API is switched off on 2027-01-01. Octorate can keep XML active for
  property 616123 for up to 10 extra days in January (requested 2026-12-26).
- Without the migration, confirming/cancelling reservations in Odoo fails (outbound
  call raises and rolls back) and OTA bookings stop arriving.
- Budget approved by the hotel: option A, 48 h.

## Current behavior (to preserve)

- Outbound: Odoo -> Octorate create (Confirmed) and cancel (Cancelled) on
  `hotel.reservation.confirmed_reservation` / `cancel_reservation` and
  `hotel.folio.action_confirm` / `action_cancel`. One call per reservation, one
  entry per room; per-room booking ids stored in `channel.manager.bb.id`.
- Inbound: Octorate push to `/test` (public, no auth) -> pull `GetBookings` ->
  create/update/cancel `hotel.reservation` (only Booking 142 and Expedia 4), partner
  lookup/creation, free-room allocation, prices per night, USD rate, tax
  'IVA Ventas 21%'.
- `recover.reservation` wizard re-imports a booking by id through a loopback POST
  to `/test`.
- Date modifications made in Odoo are never pushed (out of scope, unchanged).

## Target design

- Config (`channel.manager.config.settings` / `ir.config_parameter`): environment
  base URL, client_id, client_secret, accommodation id, channelId, webhook signing
  key. Tokens (access, refresh, expiry) stored server-side, admin-only.
- OAuth authorization-code flow: "Connect to Octorate" button -> Octorate login ->
  `/octorate/oauth/callback` stores tokens. Access token refreshed on demand
  (before expiry) via `POST /rest/v1/identity/refresh`.
- Thin API client (`octorate_client.py`): auth header, timeouts, CA bundle,
  error -> typed exception, JSON log on the record (replaces `xml_request` /
  `xml_response` usage).
- Outbound: `POST /rest/v1/reservation/{acc}` per room (multiroom shares `refer`,
  uses our `channelId` + product = `hotel.room.type.room_type_id`);
  `DELETE /rest/v1/reservation/{acc}/{id}` per stored id. Booking ids linked to the
  reservation line/room, not by list position.
- Inbound: new webhook route for RESERVATION_CREATED / CHANGE / CANCELLED,
  verifies `hmac` = HMAC-SHA1(content, whsec), answers 200 fast, ignores echoes of
  reservations created by our own channel. The importer is refactored to take a
  normalized reservation dict (Connect model), reused by webhook and recover wizard.
- Cancellation from OTA goes through `cancel_reservation` logic without calling
  Octorate back.
- Legacy XML code, `/test` route and `test2`/`test3` removed at cutover.

## Constraints

- Odoo 9.0, Python 2.7 (`openerp` namespace, `requests`, `lxml`), image
  `jobiols/odoo-jeo:9.0` (old CA store: keep `OCTORATE_CA_BUNDLE`).
- Do NOT push availability with `calendar/bulk` (Octorate: it overwrites values and
  can reopen rooms sold on OTAs).
- No secrets in git. Develop against Octorate's test environment and test property.
- Commit only inside `sources/galup-addons`, branch `feat/octorate-connect`.

## TDD

- Mode: strict TDD ON (source: session/global config).
- Runner: `oe -Q` does not work non-interactively (sudo, `9.0.debug` image, `wdb`
  link, `-it`). Equivalent command used instead (local DB `hotel_prod`, a copy of
  production without demo data, chosen by the user on 2026-12-29):
  `docker run --rm --link pg-hotel:db --link aeroo:aeroo -v /odoo_ar/odoo-9.0/hotel/config:/opt/odoo/etc -v /odoo_ar/odoo-9.0/hotel/data_dir:/opt/odoo/data -v /odoo_ar/odoo-9.0/hotel/sources:/opt/odoo/custom-addons -v /odoo_ar/odoo-9.0/hotel/backup_dir:/var/odoo/backups -e ODOO_CONF=/dev/null jobiols/odoo-jeo:9.0 -- -d hotel_prod --stop-after-init --log-level=test --test-enable -u channel_manager`
- Tests create their own records (no demo data). HTTP calls are always mocked:
  the local DB still holds the real XML ApiKey.
- Contract source: Connect OpenAPI spec downloaded 2026-12-29 from
  https://api.octorate.com/connect/rest/v1/integration/openapi.yaml
  (sha256 b3c2eea6...f718e). Its `servers` entry is `https://api.octorate.com/connect`,
  while the credentials email says `https://api.octorate.com/octobook/rest`: to be
  settled with the first real call.

## Tasks

Estimates sum to the approved 48 h.

- [x] T1 (3 h) Pin the API contract: download the Connect OpenAPI spec, write the
      field mapping (reservation create/get, webhook envelope, roomrates, token
      endpoints) and JSON fixtures; create `tests/` scaffold with one passing test.
- [ ] T2 (6 h) Config + OAuth: new settings fields, admin-only access, "Connect"
      button, `/octorate/oauth/callback` route with `state` check, token storage.
- [ ] T3 (4 h) API client: base URL per environment, bearer auth, on-demand refresh,
      timeouts, CA bundle, typed errors, request/response logging.
- [ ] T4 (1 h) Own channel: create it with `POST /rest/v1/portal/apiportal` (test
      env) and store the channelId Octorate returns.
- [ ] T5 (7 h) Outbound create/cancel: replace `send_msg`/`parse_msg` for
      reservation and folio, per-room ids linked to the line, multiroom `refer`,
      keep early-checkin/late-checkout date rules, user-facing `result_msg`.
- [ ] T6 (5 h) Webhook endpoint: route, HMAC-SHA1 verification, fast 200,
      subscription to the 3 events (`POST /rest/v1/subscription/{event}`), echo
      filtering for our own channel.
- [ ] T7 (8 h) Importer refactor: map Connect reservation -> existing create/update/
      cancel logic (partner, room allocation, prices, USD rate, tax); channel/site
      filter equivalent to Booking/Expedia; OTA cancellation via proper cancel path.
- [ ] T8 (2 h) Recover wizard: fetch with `GET /rest/v1/reservation/{acc}/{id}` and
      feed the importer directly (no loopback HTTP).
- [ ] T9 (2 h) Cleanup: remove XML code, `/test`, `test2`/`test3`, GetRoomTypes
      button (replace with a roomrates check), update views and manifest version.
- [ ] T10 (5 h) End-to-end on the Octorate test property: create, multiroom, cancel,
      OTA-like webhooks, recover; fix findings.
- [ ] T11 (5 h) Production cutover: OAuth with the hotel's user, create production
      channel (if different), subscriptions, deploy, smoke test, ask Octorate to turn
      off XML.

## Acceptance criteria

- Confirming/cancelling a reservation or folio in Odoo creates/cancels it in
  Octorate (test property), with ids stored per room.
- Booking/Expedia reservations created, modified and cancelled in Octorate reach
  Odoo through signed webhooks; invalid signatures are rejected.
- Tokens refresh without user action; no secret committed.
- Recover wizard re-imports a reservation by id.
- No call to `callApi.php` remains.

## Octorate environment facts (2026-12-28)

- App "Avemar PMS" created in the test environment. Credentials (client_id,
  client secret, webhook signing key, test property user) were received by email.
  They are never stored in git: they are entered in the Odoo settings of each server.
- API base path: `https://api.octorate.com/octobook/rest` for both test and
  production. The test app can only access properties marked "test" (test
  account/property ID 237887).
- OAuth link: `https://admin.octorate.com/octobook/identity/oauth.xhtml?client_id=..&redirect_uri=..&state=..`.
  The authorization code is valid only a few seconds: exchange it immediately.
- Redirect URI whitelist: in test we register it ourselves with the
  Api-configuration `postConfiguration` call (default is `https://localhost/`). In
  production, email openapi@octorate.com.
- Webhook signing key (`whsec_`) differs from the client secret: the secret is for
  API calls, the whsec key is for the HMAC-SHA1 of `content`.

## Open questions

- Octorate: whether the test property fires webhooks; whether channelId differs
  between test and production.
## Decisions

- 2026-12-26 (user): keep the current behavior. If Octorate is unreachable on
  confirm/cancel, the operation is blocked (rollback). Rationale: Octorate rarely
  goes down and the module has run for years without problems. Save-and-retry was
  considered and discarded. Within T3/T5 (no extra hours): short request timeout and
  a clear user error ("Octorate is not responding, try again in a few minutes").

## Delivery

- Strategy: ask-on-risk. Forecast is well above 400 authored lines, so a chained
  PR strategy will be chosen before the second commit.

## Progress

- 2026-12-26: module mapped, plan written, branch `feat/octorate-connect` created.
  Waiting for Octorate credentials (app "Avemar PMS").
- 2026-12-26: test server ready at https://avemar-test.galup.com.ar (DigitalOcean
  clone of production, DB `avemar_prod` neutralized: no Octorate XML key, crons and
  mail servers off, AFIP homologation). Redirect URI for the test app to request:
  https://avemar-test.galup.com.ar/octorate/oauth/callback.

- 2026-12-29: credentials received; T1 started (delegated writer: contract doc,
  fixtures, tests scaffold).
- 2026-12-29: T1 done. `channel_manager/doc/octorate_connect_contract.md`, JSON
  fixtures and `tests/test_connect_contract.py` (7 tests). RED observed: 6 errors
  before the fixtures/doc existed (CA test already green, the fix existed). GREEN:
  `Ran 7 tests ... OK`, re-run by the parent. Tests need
  `@common.at_install(False)` / `@common.post_install(True)` because `hotel_prod`
  has no demo data (otherwise the image runs no tests). RDD: off (global), no review.
- T1 findings for later tasks: create reservation returns an empty body (read the
  new id back by `refer`); guest `sex` is required to create; email/phone may need
  the audited `contactInfo` endpoint; no state/province field; dates end with
  `Z[UTC]`; webhook `content` is a JSON string; reply 406 stops retries; the
  `apilogin` request shape is undocumented. 13 open questions in the contract doc.

## Next step

- T1 can start now (spec is public); T2+ testing needs the credentials.
