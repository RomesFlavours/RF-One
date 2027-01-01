"""End-to-end synthetic live test for review intelligence and saved insights.

Only the isolated public staging preview is targeted. Creates at most one
synthetic record (reviewed after AI extraction). No real guest PII.
"""
from __future__ import annotations

import html
import io
import json
import re
import uuid
import urllib.parse
import urllib.request
import http.cookiejar
from PIL import Image, ImageDraw, ImageFont

BASE = "https://skxewmzb3p.us-east-1.awsapprunner.com"
assert BASE == "https://skxewmzb3p.us-east-1.awsapprunner.com"
jar = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
page = opener.open(BASE + "/communications", timeout=30).read().decode("utf-8")
assert "Click here and press Ctrl+V" in page, "New screenshot paste UI isn't deployed"
match = re.search(r'<meta name="csrf-token" content="([^"]+)"', page)
if not match:
    match = re.search(r'const token\s*=\s*"([^"]+)"', page)
assert match, "CSRF token not found in rendered preview page"
token = html.unescape(match.group(1))
print("UAT direct open no login: PASS")

def screenshot():
    im = Image.new("RGB", (1270, 850), "#ffffff")
    d = ImageDraw.Draw(im)
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 30)
        title = ImageFont.truetype("DejaVuSans.ttf", 36)
    except OSError:
        font = ImageFont.load_default(size=30)
        title = font
    d.rounded_rectangle((30, 25, 1240, 810), radius=22, fill="#ffffff", outline="#b2b7bb", width=3)
    d.text((70, 65), "Google Reviews - Rome's Flavours Mount Dora", fill="#202124", font=title)
    d.text((70, 150), "December 30, 2026", fill="#505966", font=font)
    d.text((70, 210), "Rating: 5 out of 5 stars", fill="#111111", font=font)
    d.line((70, 275, 1060, 275), fill="#d5d5d5", width=2)
    lines = [
      "Giulia was delightful and the staff were friendly.",
      "The beautiful restaurant and warm atmosphere were lovely.",
      "I loved the Fettuccine Alfredo, Via Napoli pizza,",
      "and tiramisu. The dishes were delicious and fresh.",
      "My only wish is that the pasta portion size was",
      "a little bigger. I cannot wait to come back!"
    ]
    for i, line in enumerate(lines):
        d.text((70, 315 + 66*i), line, fill="#161616", font=font)
    out = io.BytesIO()
    im.save(out, format="PNG")
    return out.getvalue()

image = screenshot()
boundary = "----rf-review-uat-" + uuid.uuid4().hex

def multipart(fields, raw):
    parts = []
    for name, value in fields.items():
        parts.append(("--"+boundary+"\r\nContent-Disposition: form-data; name=\""+name+"\"\r\n\r\n"+str(value)+"\r\n").encode())
    parts.append(("--"+boundary+"\r\nContent-Disposition: form-data; name=\"image\"; filename=\"synthetic-review.png\"\r\nContent-Type: image/png\r\n\r\n").encode() + raw + b"\r\n")
    parts.append(("--"+boundary+"--\r\n").encode())
    return b"".join(parts)

def post(path, fields):
    payload = multipart(fields, image)
    req = urllib.request.Request(BASE+path, data=payload, method="POST")
    req.add_header("Content-Type", "multipart/form-data; boundary="+boundary)
    try:
        with opener.open(req, timeout=95) as response:
            return response.status, json.loads(response.read().decode())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read().decode())

status, result = post("/communications/review/analyze", {"csrf_token":token})
if status != 200:
    print("AI ANALYSIS HTTP", status, "result", result)
    raise RuntimeError("Live AI extraction not available")
analysis = result["analysis"]
summary = {k:analysis.get(k) for k in ("review_date","stars","responsibility_area","source_channel","location","readability","review_text","mentioned_names")}
print("AI screenshot extraction:", json.dumps(summary,ensure_ascii=False))
assert analysis["review_text"] and "fettuccine alfredo" in analysis["review_text"].lower(), "Full review not extracted"
assert analysis["stars"] == 5, "Visible stars not recognized correctly"
assert analysis["review_date"] == "2026-12-30", "Visible date not recognized"
assert analysis["responsibility_area"] in ("BOH","BOTH","NONE"), "Portion concern needs a human review"
assert any(x["match_status"]=="demo_match" for x in analysis["mentioned_names"]), "DEMO Registry matching missing"
assert analysis["location"] == "MD"
insights=result.get("insights") or {}
print("BUSINESS INSIGHTS:", json.dumps(insights,ensure_ascii=False)[:6500])
assert not result.get("insight_error"), result.get("insight_error")
assert insights.get("dish_mentions"), "AI missed named dishes"
assert any("alfredo" in x.get("name","").lower() for x in insights["dish_mentions"]), "Fettuccine Alfredo not listed"
assert any("portion" in (x.get("topic","")+" "+x.get("detail","")).lower() for x in insights.get("criticisms",[])), "The 5-star review's portion concern was missed"
assert any(x["type"]=="portion_standard_check" and x["area"]=="BOH" for x in insights.get("operational_implications",[])), "Missing BOH standard check"
assert any(x["type"]=="foh_educational_opportunity" and x["area"]=="FOH"
           and x["certainty"]=="hypothesis" for x in insights.get("operational_implications",[])), "Missing FOH communication hypothesis"
assert insights.get("educational_points"), "Missing educational context for future reply"
assert insights.get("kitchen_catalog_source","").startswith("DEMO")


status, saved = post("/communications/review/save", {
    "csrf_token": token, "nonce": result["nonce"],
    "location": "MD", "review_date": analysis["review_date"],
    "stars": str(analysis["stars"]), "source_channel": analysis["source_channel"],
    "responsibility_area": analysis["responsibility_area"],
    "responsibility_reason": analysis["responsibility_reason"],
    "mentioned_names": ", ".join(x["mentioned"] for x in analysis["mentioned_names"]),
    "review_text": analysis["review_text"],
    "insights_json": json.dumps(insights,ensure_ascii=False),
    "guidelines_version": str(result.get("guidelines_version",0)),
})
assert status==200 and saved.get("ok"), (status,saved)
detail=opener.open(urllib.parse.urljoin(BASE,saved["redirect"]),timeout=30).read().decode("utf-8")
assert "2026-12-30" in detail and "What the review really says" in detail
assert "Giulia Rossi" in detail and "synthetic Registry" in detail
assert "Original screenshot" in detail
assert "Not sent" in detail
assert "Fettuccine Alfredo" in detail
assert "Pasta portion" in detail or "portion" in detail.lower()
print("PASS LIVE: 5-star screenshot with portion concern -> dishes, praise, criticism, BOH check, FOH hypothesis, educational points -> stored. No reply.")
