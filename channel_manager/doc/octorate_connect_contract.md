# Octorate Connect API contract (as used by `channel_manager`)

- Source: <https://api.octorate.com/connect/rest/v1/integration/openapi.yaml>
- SHA-256: `b3c2eea66f38424824fb1564239b4d8329f82c77332ab806f20132ff521f718e`
- Schema names below (`Api...`) refer to `components.schemas` of that file.
- Nothing here was verified against a live server. The fixtures in
  `tests/fixtures/` are synthetic: they follow the spec schemas and examples and
  are not captured traffic.

## Base URL

`https://api.octorate.com/connect` for test and production, confirmed by Octorate
on 2026-12-30. It matches the spec `servers` entry and the OAuth
`tokenUrl`/`refreshUrl`. The `https://api.octorate.com/octobook/rest` path in the
credentials email is not used. The base URL stays configurable. Paths below are
relative to the base and written as in the spec (`/rest/v1/...`). The spec lists a
`403 WrongEnviroment` error.

## Authentication

| Scheme | Grant | Used for |
|---|---|---|
| `OAuthLogin` | authorization code, one token per property (or network) | reservations, subscriptions, room rates |
| `ApiOperations` | client credentials | `/rest/v1/api/configuration`, `/rest/v1/portal/apiportal`, `/rest/v1/meta/portals` |

Both send `Authorization: Bearer <access_token>`. The spec also declares a global
`Key` requirement but never defines that scheme.

### Authorization code flow

1. Browser: `https://admin.octorate.com/octobook/identity/oauth.xhtml?client_id=..&redirect_uri=..&state=..`.
   The `redirect_uri` must be allow-listed. The `code` is valid for a few seconds.
2. `token`: `POST /rest/v1/identity/token`, form encoded.
3. `refresh`: `POST /rest/v1/identity/refresh`, form encoded. Optional query `rotate_refresh`.

| Operation | Request fields | Response (`OAuthToken2`) |
|---|---|---|
| `token` | `client_id`, `client_secret`, `code`, `redirect_uri`, `grant_type` (all required; the spec says `grant_type=code`, not `authorization_code`) | `access_token`, `refresh_token`, `expires_in`, `token_type`, `expireDate` (deprecated), `accessToken` |
| `refresh` | `client_id`, `client_secret`, `refresh_token` (no `grant_type` listed) | same |

The access token lasts 24h; the refresh token does not expire. The spec example
of a `refresh` response carries no `expires_in`: the client then assumes 24h.

### Error bodies

Schema `ApiError`: `type` (error name, e.g. `ApiSecurityException`,
`ApiQuotaException`, `WrongEnviroment`), `message`, `human_name`, `element`,
`machine_name`, `suggestion`. Only `type` is logged and shown.

### Client credentials flow

`apilogin`: `POST /rest/v1/identity/apilogin`. The spec only names it as the
`tokenUrl` of the `ApiOperations` scheme. Octorate's authentication guide
(<https://api.octorate.com/connect/showcases/authentication.html>, "Admin
Operations Flow") documents it: form-encoded `client_id` and `client_secret` only
(no `grant_type`), answer `{"access_token": ..., "expireDate": ...}`, token valid
for about an hour. Verified on 2026-12-31: that token reads
`GET /rest/v1/api/configuration` (HTTP 200, `environment: SANDBOX`, category
`PMS`, permissions accommodation/content READONLY, reservation/cardDetail
READWRITE). With `grant_type=client_credentials` added, `apilogin` still answered
with a token, but `POST /rest/v1/portal/apiportal` rejected the call with
`403 ApiLoginInvalid` (cause not isolated). The token is used once and never
stored.

## Own channel (API portal)

The "Create Octorate channel" button (Settings administrators only) calls
`apilogin` and then `POST /rest/v1/portal/apiportal` with that token and this
JSON body:

```json
{
  "internalName": "avemar_pms",
  "externalName": "Avemar PMS",
  "website": "https://avemar.galup.com.ar",
  "loginUrl": "https://avemar.galup.com.ar",
  "banner": "https://avemar.galup.com.ar/logo.png",
  "requiresHotelId": false,
  "contentMetas": []
}
```

- `calendarValues` is omitted: we do not want ARI.
- `contentMetas` is required, has no minimum size and no enum; `[]` means no
  managed content (`null` would clear it).
- `banner` is required. The spec examples for images send a URL; we send the
  public company logo of the production server.

Response handling (the spec only says `default`):

- Any 2xx is a success. The portal id is read from `id`, or `data.id`, and
  stored in `octorate.connect.portal_id`. Without a numeric id, `unknown` is
  stored.
- While `portal_id` is set, the button refuses to create another channel; delete
  the system parameter to allow it.
- The dialog shows the HTTP status, the response field names and the portal id.
  The administrator then emails Octorate to confirm the `channelId` and writes it
  in the "Channel Id" setting; it is not copied from `portal_id` automatically.
- After a timeout on `apiportal` the channel may exist: ask Octorate before
  retrying.

## Operations

| Operation | Method and path | Auth | Required request | Response fields we need |
|---|---|---|---|---|
| `getConfiguration` | `GET /rest/v1/api/configuration` | `ApiOperations` | none | `ApiConfigurationResponse`: `environment`, `redirectUri`, `active`, `permissions.reservation`, `quotaLimit`, `quotaStatus` |
| `postConfiguration` | `PATCH /rest/v1/api/configuration` | `ApiOperations` | only the fields to change (`ApiConfigurationRequest`), e.g. `redirectUri` (https) | same as above |
| `createPortal` | `POST /rest/v1/portal/apiportal` | `ApiOperations` | `ApiPortalRequestDTO`: `internalName`, `externalName`, `banner`, `contentMetas`, `loginUrl`, `requiresHotelId`, `website` | **undocumented**; we need the portal `id` (our `channelId`), see `ApiPortalDTOResp` in `GET /rest/v1/meta/portals` |
| `createSingleReservation` | `POST /rest/v1/reservation/{accommodation}` (query `availability`, default `true`, decrements availability) | `OAuthLogin` | `ApiReservationReqDTO`, see below | **undocumented** (`default`, empty JSON); we need the new `id` |
| `findReservation` | `GET /rest/v1/reservation/{accommodation}/{id}` (marked deprecated in favour of the list with `ids[]`) | `OAuthLogin` | path ids | `ApiReservationRespDTO` |
| `findReservations` | `GET /rest/v1/reservation/{accommodation}` | `OAuthLogin` | none; useful query: `ids[]`, `refer`, `source`, `status`, `type`, `startDate`, `endDate`, `page`, `size` (max 200, default 20) | list of `ApiReservationRespDTO` |
| `deleteReservation` | `DELETE /rest/v1/reservation/{accommodation}/{id}` | `OAuthLogin` | path ids | `ApiReservationRespDTO`; `409` if the reservation moved to another property |
| `deleteGroupReservations` | `DELETE /rest/v1/reservation/{accommodation}/group/{refer}` | `OAuthLogin` | path `refer` | list of `ApiReservationRespDTO` |
| `createSubscription` | `POST /rest/v1/subscription/{event}` | `OAuthLogin` | form `url` (https) | `WebhookSubscription`: `id`, `type`, `endpoint`, `enabled` |
| `listSubscriptions` | `GET /rest/v1/subscription/list` ("supported" subscriptions) | `OAuthLogin` | none | undocumented |
| `retrieveSubscriptions` | `GET /rest/v1/subscription` (active subscriptions) | `OAuthLogin` | none | undocumented |
| `deleteSubscription` | `DELETE /rest/v1/subscription/{id}` | `OAuthLogin` | path `id` | undocumented |
| `getListings` (v2; `getListingsV3` also exists) | `GET /rest/v2/roomrates/{accommodation}` (query `ids[]`, `fields`, `page`, `size`) | `OAuthLogin` | none | list of `ApiRoomDTO`: `id`, `name`, `accommodationId`, `adults`, `children`, `quantity`, `derivedRule` |
| `getReservationContactInfo` | `POST /rest/v2/reservation/{accommodation}/{refer}/contactInfo` | `OAuthLogin` | no body; may need special permission; audited | `ApiReservationContactInfoDTO`: `email`, `phone`, `bookerGivenName`, `bookerFamilyName` |

Quota is limited and dynamic; responses carry `X-RateLimit-Remaining`.

### Create request (`ApiReservationReqDTO`)

Required: `channelId`, `product`, `refer`, `checkin`, `checkout`, `createTime`,
`updateTime`, `roomGross`, `totalGuest`, `totalChildren`, `totalInfants`,
`guests`. Each `ApiReservationGuestDTO` requires `type` (`BOOKER`/`GUEST`),
`givenName`, `familyName`, `sex` (`MALE`/`FEMALE`), `checkin`, `checkout`
(`yyyy-MM-dd`). Optional and useful: `status` (`CONFIRMED`), `channelRefer`,
`privateNotes`.

Our choice: one reservation per room, rooms of one booking share `refer`,
`channelId` is our own portal, `product` is the Octorate room id (equal to the
legacy XML `Roomid`, stored in `hotel.room.type.room_type_id`).
`calendar/bulk` is not used.

### Room types and derived rates

`ApiRoomDTO` lists room types and rates alike. A rate carries `derivedRule`
(`DerivedRule`): `parent` (integer id of the parent product), `price`
(`CALENDAR`, `INCREMENT`, `PERCENT`), `priceValue`, `priceRound`, and booleans
`availability`, `stay`, `restrictions`, `stopSell`. A reservation `product` may
be a rate id, so map it to a room type through `derivedRule.parent`.

## Reservation model -> Odoo mapping

Schema `ApiReservationRespDTO`. Status `found` means the spec has the field;
those paths are checked against the fixtures by `tests/`. `guests[BOOKER]` is
the guest with `type == "BOOKER"`.

| Legacy XML / webhook field | Odoo target | Connect field | Status | Notes |
|---|---|---|---|---|
| `Channel` | `channel_manager_id` | `channelId` | found | `channel.manager.xml_id` holds the legacy site id |
| `siteid` (filter: Booking 142, Expedia 4) | filter, `channel_manager_id` | `channelId` | found | the spec example uses `142` for "Booking"; Expedia's id is not confirmed |
| `site` | recover wizard | `channelName` | found | human friendly, do not match on it |
| `propertyid` | config `property_id` | `accommodation.id` | found | string |
| `StartDate` | `checkin_date` | `guests[BOOKER].checkin`, `checkin` | found | guest value is a date; reservation value is a UTC date-time |
| `EndDate` | `checkout_date` | `guests[BOOKER].checkout`, `checkout` | found | same |
| `ResId` | `res_id` | `refer`, `channelRefer` | found | which one is the OTA id is open |
| `BbliverateId` | `bb_id` | `id` | found | integer |
| `BbliverateTimestamp` | `create_date` | `createTime` | found | UTC |
| `ResCreationDate` | `res_creation_date` | `createTime` | found | convert to local date |
| `TotalPrice`, `price` | `dolar` | `roomGross`, `currency` | found | gross of the room only; extras are in `priceBreakdown` |
| `CustomerFName` | partner `name` | `guests[BOOKER].givenName`, `guests[BOOKER].familyName` | found | split in two |
| `CustomerEmail` | partner `email` | `guests[BOOKER].email` | found | may be withheld, see open questions |
| `CustomerPhone` | partner `phone` | `guests[BOOKER].phone` | found | may be withheld, see open questions |
| `CustomerNote` | `observations` | `channelNotes` | found | |
| `CustomerAddress` | partner `street` | `guests[BOOKER].address` | found | |
| `CustomerCity` | partner `city` | `guests[BOOKER].city` | found | |
| `CustomerState` | partner `street2` | | not found | no state/province on the guest |
| `CustomerPostCode` | partner `zip` | `guests[BOOKER].zipCode` | found | |
| `CustomerCountry` | partner `country_id` | `guests[BOOKER].residenceCountry` | found | ISO alpha-2 |
| `CustomerNationality` | partner `nationality_id` | `guests[BOOKER].nationality` | found | ISO alpha-2 |
| `Adult` | `adults` | `totalGuest`, `totalChildren` | found | derived: `totalGuest - totalChildren`; whether infants are counted is open |
| `Child` | `children` | `totalChildren` | found | |
| `Units` | line `cantidad` | | not found | one reservation is one room |
| `Price` (per room) | line `list_price` | `roomGross` | found | divide by nights |
| `RoomTypeId` | line category | `product` | found | may be a derived rate id |
| `BbliverateNumberId` | `bb_id_list` | `id` | found | each room has its own reservation id |
| webhook `status` (`new`, `modification`, cancel) | `state` | `status` | found | plus the webhook `type` |

Value notes:

- `status`: `CONFIRMED`, `WAITING`, `CANCELLED`.
- Date-times in the examples look like `2020-03-19T23:00:00Z[UTC]`; the `[UTC]`
  suffix must be stripped before parsing. Convert with `accommodation.timeZone`.
- Multiroom: same `refer`, one `id` per room. Fetch the siblings with
  `findReservations?refer=` and build one Odoo reservation with several lines.
  `rooms`/`grouped` only matter when the list is queried with `groupResults`.
- Recognizing our own reservations (to avoid importing our pushes back):
  `channelId` equals our portal id. `api` and `guests[].source == "API"` are
  weaker hints.

## Importing reservations

Webhook deliveries are normalized (`octorate_import.py`) and applied
(`models/reservation_import.py`): one `hotel.reservation` per OTA booking, one
line per room. Each room id is kept in `channel.manager.bb.id` with its line and
the last product, gross, adults and children received.

| Subject | Behavior |
|---|---|
| Portal | `channelId` must equal the `xml_id` of a `channel.manager` record (142 Booking.com, 4 Expedia, editable in "Portales"); anything else is ignored |
| Booking id (`res_id`) | `channelRefer`, else `refer`; both are searched |
| Guest | name `GIVEN FAMILY` in upper case; an existing partner with that name is reused and not modified |
| Stay dates | `checkin`/`checkout` seen in `accommodation.timeZone`; guest dates only as fallback; stored 15:00 and 13:00 UTC |
| Price | line price = `roomGross` / nights; only USD (or no currency) is accepted |
| `dolar` | sum of `roomGross` of the booking's rooms, for every channel (Booking.com too, as legacy summed its nightly prices) |
| `status` | `CANCELLED` cancels whatever the event type; `WAITING` is imported like `CONFIRMED` |
| Room type | `hotel.room.type.room_type_id` = `product`; unknown id (derived rates included) is an error |
| Allocation | first room of the category free every night; none is an error |
| Repetitions | nothing new changes nothing; a delivery with an older `updateTime` than a processed one, or for a cancelled room, is ignored |
| Changed dates | the whole reservation moves, keeping each room when it is still free |
| Cancellation | removes the room's line; the last one cancels the reservation, without calling Octorate |
| By hand | checked-in (`done`) reservations, reservations cancelled in Odoo and legacy multiroom reservations whose room ids do not match are not changed: the event is marked error |

Reservations imported by the legacy XML code are recognized by booking id or
room id and are not duplicated.

## Webhooks

Events (path values of `createSubscription`): `RESERVATION_CREATED`,
`RESERVATION_CHANGE`, `RESERVATION_CANCELLED`. Also in the enum:
`RESERVATION_CONFIRMED`, `CONTENT_NOTIFICATION`, `CONTENT_PUSH`,
`PORTAL_SUBSCRIPTION_CALENDAR`, `CHAT_MESSAGE_RECEIVED`.

The envelope has no named schema; it is described by the text and examples of
`createSubscription`:

| Field | Meaning |
|---|---|
| `content` | **JSON string** holding the reservation (same model as above) |
| `hmac` | HMAC-SHA1, lowercase hex, of `content` exactly as received, keyed with the webhook key |
| `type` | event name |
| `reference` | string; the reservation id in the example |
| `id` | present in some examples |
| `retry` | attempt counter |
| `createTime` | present in some examples |
| `subscription` | `WebhookSubscription`: `id`, `apiMember`, `type`, `endpoint`, `createTime`, `processTime`, `enabled`, `priority` |

The webhook key is not the `client_secret`: Octorate support sends it, and a new
one invalidates the old one at once (legacy API key applications sign with that
key). The reservation example in the spec shows no `hmac` although the text says
every webhook has one: reject unsigned calls.

Delivery: reply `200` quickly and process afterwards; any other code is retried
for up to 2 days, except `406` which stops retries. Order is not guaranteed and
duplicates within 5 minutes are only "generally" merged, so processing must be
idempotent.

The fixtures are signed with the fake key `fixture-webhook-key`.

### Our endpoint

`POST <web.base.url>/octorate/webhook`, public; the signature is the only
authentication. Odoo must resolve a single database without a session cookie.

| Answer | When |
|---|---|
| `200 OK` | signature valid: the event is stored, also when ignored or when processing fails |
| `400 Bad request` | the body is not a JSON object or `content` is not a string |
| `401 Unauthorized` | missing or wrong `hmac`, or no webhook key configured; nothing is stored |
| `500` | the event could not be stored (database down): Octorate retries |

Stored events are listed in the "Octorate Webhooks" menu. A failed one keeps
state `error` and can be processed again by a Settings administrator. Ignored:
unsupported event type, another accommodation, `channelId` equal to ours, and
an event identical (type, reservation id, content) to a processed one.

### Subscribing

The "Subscribe webhooks" button (Settings administrators only) needs an https
`web.base.url` and the webhook key. It calls `GET /rest/v1/subscription` once
(response undocumented: a bare array or `{"data": [...]}` of
`WebhookSubscription` is accepted) and, for each of the three reservation events
not yet subscribed to our endpoint:

```
POST /rest/v1/subscription/RESERVATION_CREATED
Content-Type: application/x-www-form-urlencoded

url=https%3A%2F%2F<host>%2Foctorate%2Fwebhook
```

## Recover wizard

"Recuperar Reserva" (portal form; groups Channel Manager or Settings) asks for
one Connect reservation id and calls
`GET /rest/v1/reservation/{accommodation}/{id}` with the configured
accommodation id (a bare object; a `{"data": {...}}` wrapper is accepted too).
The result goes through the same importer and filters as the webhooks: `status`
`CANCELLED` cancels, anything else creates or updates; another accommodation is
refused; our own `channelId` imports nothing. The portal is taken from the
reservation, not from the form the wizard was opened on. Recovering stores no
webhook event, so it adds nothing to the history used to discard late or
cancelled deliveries.

## Open questions

1. ~~Which base URL is right for test and for production?~~ Resolved: see Base URL.
2. Exact `apilogin` request and response (no operation in the spec).
3. Response of `createSingleReservation`: does it return the new `id`? If not,
   read it back with `findReservations?refer=`.
4. Response of `createPortal`, and whether it returns our `channelId`. Is the
   `banner` URL and the empty `contentMetas` accepted? Does `portal_id` differ
   from test to production?
5. For OTA bookings, is the OTA reservation id `channelRefer` or `refer`, and
   what does `refer` look like? Today `res_id` stores the legacy `ResId`.
6. `channelId` of Expedia (legacy `4`); is `142` really Booking.com? `otaId` also
   exists and is not described.
7. `sex` is required to create a guest and Odoo does not hold it: which value to
   send?
8. Are email and phone sent in reservations and webhooks, or only through
   `contactInfo`? The guest schema says they are never returned
   (`emailAvailable`, `phoneAvailable`) but the examples include them. Do we have
   the permission for `contactInfo`?
9. Multiroom: is one webhook sent per room, and do per-room ids of OTA bookings
   share `channelRefer` as well as `refer`?
10. Response envelopes: schemas declare bare arrays/objects, examples wrap them
    in `{"data": [...], "page": {...}}`. The client should accept both.
11. `currency` is an object in the schema and a string (`"EUR"`) in examples.
    The examples also use `totalGross`, which the schema does not declare.
12. Are subscriptions per application or per property token?
13. Do webhooks for reservations we create ourselves come back to us?
14. Is the legacy `BbliverateNumberId` the same id as the Connect reservation
    `id`? Reservations made before the cutover are matched by it.
15. Can `product` be a derived rate id for OTA bookings? If so it has to be
    resolved through `derivedRule.parent` (not done: it needs a roomrates call).
16. Are OTA prices always in USD for this property?
17. Can the rooms of one booking have different dates?
18. Does a reactivated reservation keep its `id`? Today it would be ignored.
