// Vercel serverless function: receives sign-ups from the SIF Partner Hub and writes them to Zoho CRM.
//
// Zoho CRM (set these in Vercel → Project → Settings → Environment Variables):
//   ZOHO_CLIENT_ID, ZOHO_CLIENT_SECRET, ZOHO_REFRESH_TOKEN   a Zoho "Self Client" with scope ZohoCRM.modules.ALL
//   ZOHO_ACCOUNTS_URL  default https://accounts.zoho.in
//   ZOHO_API_DOMAIN    default https://www.zohoapis.in
// Matching (see tools/ZOHO_SYNC.md): Partner by ARN → Partner by phone → Onboarding Lead by ARN or mobile,
// else a new Onboarding Lead (upsert on SIF_Hub_Lead_ID). Existing partners only get the SIF Hub fields.
//
// Optional: LEAD_WEBHOOK_URL also receives every lead as JSON. With neither set, leads go to the function logs.
const FIELDS = ["id", "update", "name", "mobile", "city", "arn", "noArn", "vd", "consent", "source", "want", "doc", "waitlist",
  "eventClicked", "utm_source", "utm_medium", "utm_campaign", "utm_content", "ref", "nfoAlerts", "referrer", "landedAt", "visit", "at", "updatedAt", "page"];

const ACCOUNTS = process.env.ZOHO_ACCOUNTS_URL || "https://accounts.zoho.in";
const API = (process.env.ZOHO_API_DOMAIN || "https://www.zohoapis.in") + "/crm/v8";
let token = null, tokenExp = 0;

async function zohoToken() {
  if (token && Date.now() < tokenExp) return token;
  const q = new URLSearchParams({ refresh_token: process.env.ZOHO_REFRESH_TOKEN, client_id: process.env.ZOHO_CLIENT_ID,
    client_secret: process.env.ZOHO_CLIENT_SECRET, grant_type: "refresh_token" });
  const r = await fetch(ACCOUNTS + "/oauth/v2/token?" + q, { method: "POST" });
  const j = await r.json();
  if (!j.access_token) throw new Error("zoho token: " + (j.error || r.status));
  token = j.access_token; tokenExp = Date.now() + ((j.expires_in || 3600) - 300) * 1000;
  return token;
}

async function zoho(method, path, body) {
  const r = await fetch(API + path, { method, headers: { Authorization: "Zoho-oauthtoken " + await zohoToken(), "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined });
  if (r.status === 204) return null;
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error("zoho " + method + " " + path.split("?")[0] + " " + r.status + " " + JSON.stringify(j).slice(0, 300));
  return j;
}

async function find(module, query, fields) {
  const j = await zoho("GET", "/" + module + "/search?" + query + "&fields=" + fields + "&per_page=1");
  return j && j.data && j.data[0] || null;
}

// Zoho datetime: 2026-12-02T18:05:00+05:30
function ist(iso) {
  const d = new Date(iso || Date.now()); if (isNaN(d)) return ist();
  return new Date(d.getTime() + 19800000).toISOString().slice(0, 19) + "+05:30";
}

function shape(lead) {
  const digits = String(lead.arn || "").replace(/\D/g, "");
  const arn = digits.length >= 3 && digits.length <= 7 ? "ARN-" + digits : null;
  const mobile = /^[6-9]\d{9}$/.test(String(lead.mobile || "")) ? String(lead.mobile) : null;
  const src = String(lead.source || "").toLowerCase(), interest = [];
  if (lead.want === "sif-decoder" || lead.doc === "D") interest.push("SIF Decoder");
  if (lead.waitlist === true || src === "waitlist") interest.push("Batch waitlist");
  else if (/batch|starter|register/.test(src)) interest.push("NISM V-D batch");
  if (src === "lms") interest.push("LMS access");
  if (src === "notify") interest.push("Batch alerts");
  if (/webinar/i.test(String(lead.eventClicked || ""))) interest.push("SIF webinar");
  const nism = lead.vd === "Certified" ? "Certified" : (lead.vd === "Not yet" || lead.vd === "No") ? "Not certified" : null;
  return { arn, mobile, interest, nism, when: ist(lead.updatedAt || lead.at) };
}

const merge = (a, b) => [...new Set([...(a || []), ...b])];

async function toZoho(lead) {
  const s = shape(lead);
  const enc = encodeURIComponent;
  let rec = null, module = null, match = null;
  if (s.arn) { rec = await find("Contacts", "criteria=" + enc("(ARN:equals:" + s.arn + ")"), "id,SIF_Hub_Interest,SIF_Decoder_Downloaded"); if (rec) { module = "Contacts"; match = "partner-arn"; } }
  if (!rec && s.mobile) { rec = await find("Contacts", "phone=" + s.mobile, "id,SIF_Hub_Interest,SIF_Decoder_Downloaded"); if (rec) { module = "Contacts"; match = "partner-mobile"; } }
  if (!rec && s.arn) { rec = await find("Leads", "criteria=" + enc("(ARN:equals:" + s.arn + ")"), "id,SIF_Hub_Interest,ARN,Mobile"); if (rec) { module = "Leads"; match = "lead"; } }
  if (!rec && s.mobile) { rec = await find("Leads", "phone=" + s.mobile, "id,SIF_Hub_Interest,ARN,Mobile"); if (rec) { module = "Leads"; match = "lead"; } }
  if (!rec && lead.update) { rec = await find("Leads", "criteria=" + enc("(SIF_Hub_Lead_ID:equals:" + lead.id + ")"), "id,SIF_Hub_Interest,ARN,Mobile"); if (rec) { module = "Leads"; match = "lead"; } }

  const sif = { SIF_Hub_Last_Seen: s.when };
  if (s.interest.length) sif.SIF_Hub_Interest = merge(rec && rec.SIF_Hub_Interest, s.interest);
  if (s.nism) sif.NISM_V_D_Status = s.nism;
  if (lead.source) sif.SIF_Hub_Entry = String(lead.source).slice(0, 120);
  if (lead.nfoAlerts === true) sif.SIF_NFO_Alerts = true;

  if (rec && module === "Contacts") {
    if (s.interest.includes("SIF Decoder") && !rec.SIF_Decoder_Downloaded) sif.SIF_Decoder_Downloaded = s.when;
    await zoho("PUT", "/Contacts", { data: [{ id: rec.id, ...sif }], trigger: [] });
    return { module, id: rec.id, match };
  }
  if (rec) {
    if (s.arn && !rec.ARN) sif.ARN = s.arn;
    if (s.mobile && !rec.Mobile) sif.Mobile = s.mobile;
    await zoho("PUT", "/Leads", { data: [{ id: rec.id, ...sif }], trigger: [] });
    return { module, id: rec.id, match };
  }
  if (lead.update) return { module: null, id: null, match: "update-no-record" };

  const parts = String(lead.name || "").trim().split(/\s+/).filter(Boolean);
  const data = { ...sif,
    Last_Name: parts.length ? parts.pop() : (s.arn ? "SIF Hub " + s.arn : "SIF Hub lead"),
    First_Name: parts.join(" ") || undefined,
    Mobile: s.mobile || undefined, ARN: s.arn || undefined, Is_ARN_Holder: !!s.arn, City: lead.city || undefined,
    Lead_Source: "Web Download", Lead_Status: "New Lead",
    UTM_Source: lead.utm_source, UTM_Medium: lead.utm_medium, UTM_Campaign: lead.utm_campaign, UTM_Content: lead.utm_content,
    SIF_Hub_First_Seen: s.when, SIF_Hub_Lead_ID: String(lead.id).slice(0, 40), SIF_Hub_Referred_By: lead.ref ? String(lead.ref).slice(0, 40) : undefined };
  const j = await zoho("POST", "/Leads/upsert", { data: [data], duplicate_check_fields: ["SIF_Hub_Lead_ID"], trigger: ["workflow"] });
  const d = j && j.data && j.data[0];
  if (!d || d.status !== "success") throw new Error("zoho upsert: " + JSON.stringify(d).slice(0, 300));
  return { module: "Leads", id: d.details.id, match: "new" };
}

module.exports = async (req, res) => {
  if (req.method !== "POST") { res.setHeader("Allow", "POST"); return res.status(405).json({ ok: false }); }
  let body = req.body;
  if (typeof body === "string") { try { body = JSON.parse(body); } catch (e) { body = null; } }
  if (!body || typeof body !== "object" || !body.id) return res.status(400).json({ ok: false, error: "Missing lead" });
  const lead = {};
  for (const k of FIELDS) if (body[k] !== undefined) lead[k] = typeof body[k] === "string" ? body[k].slice(0, 300) : body[k];
  if (!lead.update) {
    const okMobile = lead.name && /^[6-9]\d{9}$/.test(String(lead.mobile || ""));
    const okArn = /^(ARN-?)?\d{3,7}$/i.test(String(lead.arn || ""));
    if (!okMobile && !okArn) return res.status(400).json({ ok: false, error: "Need name and mobile, or an ARN" });
  }
  lead.receivedAt = new Date().toISOString();
  const useZoho = process.env.ZOHO_REFRESH_TOKEN && process.env.ZOHO_CLIENT_ID && process.env.ZOHO_CLIENT_SECRET;
  const hook = process.env.LEAD_WEBHOOK_URL;
  try {
    let zr = null;
    if (useZoho) zr = await toZoho(lead);
    if (hook) {
      const r = await fetch(hook, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ...lead, zoho: zr }) });
      if (!r.ok && !useZoho) throw new Error("webhook " + r.status);
    }
    console.log("SIF_LEAD", JSON.stringify({ ...lead, zoho: zr }));
    return res.status(200).json({ ok: true, id: lead.id, match: zr && zr.match });
  } catch (e) {
    console.error("SIF_LEAD_FAILED", e.message, JSON.stringify(lead));
    return res.status(502).json({ ok: false });
  }
};

module.exports.shape = shape;
