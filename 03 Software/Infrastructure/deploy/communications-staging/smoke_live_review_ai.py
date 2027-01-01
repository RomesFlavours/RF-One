"""End-to-end synthetic live test for screenshot extraction using AWS Bedrock.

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
    im = Image.new("RGB", (1180, 700), "#ffffff")
    d = ImageDraw.Draw(im)
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 32)
        title = ImageFont.truetype("DejaVuSans.ttf", 42)
    except OSError:
        font = ImageFont.load_default(size=30)
        title = font
    d.rounded_rectangle((30, 25, 1150, 670), radius=22, fill="#ffffff", outline="#b2b7bb", width=3)
    d.text((70, 65), "Google Reviews - Rome's Flavours Mount Dora", fill="#202124", font=title)
    d.text((70, 150), "December 30, 2026", fill="#505966", font=font)
    d.text((70, 210), "Rating: 2 out of 5 stars", fill="#111111", font=font)
    d.line((70, 275, 1060, 275), fill="#d5d5d5", width=2)
    lines = [
      "Giulia was very helpful and kind, but we waited",
      "too long for table service. The carbonara arrived",
      "cold. It was disappointing overall."
    ]
    for i, line in enumerate(lines):
        d.text((70, 320 + 65*i), line, fill="#161616", font=font)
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
assert analysis["review_text"] and "carbonara" in analysis["review_text"].lower(), "Full review not extracted"
assert analysis["stars"] == 2, "Visible stars not recognized correctly"
assert analysis["review_date"] == "2026-12-30", "Visible date not recognized"
assert analysis["responsibility_area"] == "BOTH", "BOH+FOH issues not recognized"
assert any(x["match_status"]=="demo_match" for x in analysis["mentioned_names"]), "DEMO Registry matching missing"
assert analysis["location"] == "MD"

status, saved = post("/communications/review/save", {
    "csrf_token": token, "nonce": result["nonce"],
    "location": "MD", "review_date": analysis["review_date"],
    "stars": str(analysis["stars"]), "source_channel": analysis["source_channel"],
    "responsibility_area": analysis["responsibility_area"],
    "responsibility_reason": analysis["responsibility_reason"],
    "mentioned_names": ", ".join(x["mentioned"] for x in analysis["mentioned_names"]),
    "review_text": analysis["review_text"],
})
assert status==200 and saved.get("ok"), (status,saved)
detail=opener.open(urllib.parse.urljoin(BASE,saved["redirect"]),timeout=30).read().decode("utf-8")
assert "2026-12-30" in detail and "BOH + FOH" in detail
assert "Giulia Rossi" in detail and "synthetic Registry" in detail
assert "Original screenshot" in detail
assert "Not sent" in detail
print("PASS LIVE: paste-screen AI reads date/stars/full review, BOH+FOH, synthetic Registry; confirmation saves; no reply.")
