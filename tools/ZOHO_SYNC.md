# SIF Partner Hub → Zoho CRM

How website leads from the SIF Partner Hub go into Zoho CRM and get matched to existing partners.

## Zoho fields (created 2 Dec 2026)

| Module (UI name) | Field | API name | Type |
|---|---|---|---|
| Onboarding Leads (`Leads`) | SIF Hub Interest | `SIF_Hub_Interest` | multi-select: SIF Decoder, NISM V-D batch, Batch waitlist, SIF webinar, LMS access, Batch alerts |
| | NISM V-D Status | `NISM_V_D_Status` | picklist: Certified, Not certified, Not asked |
| | SIF Hub First Seen | `SIF_Hub_First_Seen` | datetime |
| | SIF Hub Last Seen | `SIF_Hub_Last_Seen` | datetime |
| | SIF Hub Entry | `SIF_Hub_Entry` | text: where on the page the lead came in |
| | SIF Hub Lead ID | `SIF_Hub_Lead_ID` | text, unique: the website lead id (makes re-syncs safe) |
| | SIF Hub Referred By | `SIF_Hub_Referred_By` | text: lead id of the partner who shared the link |
| | UTM Content | `UTM_Content` | text |
| Partners (`Contacts`) | SIF Hub Interest | `SIF_Hub_Interest` | multi-select (same values) |
| | NISM V-D Status | `NISM_V_D_Status` | picklist |
| | SIF Decoder Downloaded | `SIF_Decoder_Downloaded` | datetime |
| | SIF Hub Last Seen | `SIF_Hub_Last_Seen` | datetime |
| | SIF Hub Entry | `SIF_Hub_Entry` | text |

Existing fields used: `Contacts.ARN` (unique, stored as `ARN-123456`), `Contacts.Phone`, `Leads.ARN`, `Leads.Mobile`,
`Leads.Is_ARN_Holder`, `Leads.Lead_Source`, `Leads.Lead_Status`, `Leads.UTM_Source/Medium/Campaign`, `Leads.Linked_Partner` (lookup to Partners), Tags.

## Matching rules

For each website lead (`leads/<id>` in the page's database, or an Onboarding Lead created by the Zoho webform):

1. `arn` = `"ARN-" + digits` when the ARN has 3–7 digits; `mobile` = 10-digit mobile.
2. Match in order: Partner by ARN → Partner by Phone → Onboarding Lead by ARN or Mobile.
3. **Partner matched:** add the new interest values to `SIF_Hub_Interest` (never remove), set `NISM_V_D_Status` if known,
   `SIF_Decoder_Downloaded` (first download only), `SIF_Hub_Last_Seen`, `SIF_Hub_Entry`. No other partner field changes.
4. **Onboarding Lead matched:** same SIF fields; fill ARN / Mobile only if empty.
5. **No match:** upsert an Onboarding Lead on `SIF_Hub_Lead_ID` with name, Mobile, ARN, `Is_ARN_Holder`, City,
   `Lead_Source = Web Download`, `Lead_Status = New Lead`, UTM fields, SIF fields, tag `SIF Partner Hub`.
6. Website Onboarding Leads whose ARN matches a Partner get `Linked_Partner` set.
7. Write `zoho: {module, id, match, syncedAt}` back on the website lead so it is never synced twice; on failure leave it for the next run.

Interest mapping from the lead record: `want = sif-decoder` or `doc = D` → SIF Decoder; batch / starter / register / decoder source → NISM V-D batch;
`waitlist` → Batch waitlist; `source = lms` → LMS access; `source = notify` → Batch alerts; webinar click → SIF webinar.
`vd = Certified` → Certified; `vd = Not yet / No` → Not certified.

## Where it runs

On Vercel, `api/lead.js` applies these rules the moment a form is submitted (the page posts every lead and every
update to `/api/lead`). It needs three Vercel environment variables from a Zoho **Self Client** (api-console.zoho.in,
scope `ZohoCRM.modules.ALL`): `ZOHO_CLIENT_ID`, `ZOHO_CLIENT_SECRET`, `ZOHO_REFRESH_TOKEN`
(`ZOHO_ACCOUNTS_URL` / `ZOHO_API_DOMAIN` default to the India data centre). Until they are set, leads are written to the
Vercel function logs (`SIF_LEAD ...`).
