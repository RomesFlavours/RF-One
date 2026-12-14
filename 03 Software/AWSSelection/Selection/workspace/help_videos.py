"""Hiring videos: six short tutorials on one page, for anyone who hires.

The video files are not in the code. In AWS they live in the Selection
documents bucket under HELP_PREFIX and are streamed through a short-lived
signed link, so only a signed-in RF-One user can open them. Locally they are
read from <upload dir>/help-videos. Replacing a file there updates the page
without a release.
"""
from __future__ import annotations

import os

from flask import abort, redirect, send_from_directory

HELP_PREFIX = "selection/help-videos/"
LINK_SECONDS = 3600

VIDEOS = [
    ("1", "The big picture", "1-the-big-picture.mp4",
     "The tabs, the buttons on Job Position and Applications, and how five applications become five separate decisions."),
    ("2", "When someone applies", "2-when-someone-applies.mp4",
     "What a candidate sees on our website, the emails that go out, and how to upload a résumé yourself."),
    ("3", "Reviewing applications", "3-reviewing-applications.mp4",
     "Apply Filters and Rules, reading the suggestions, and keeping people from waiting."),
    ("4", "Interviews", "4-interviews.mp4",
     "Booking a time or sending a link, the invitation email, the Calendar, and the interview sheet."),
    ("5", "Hired or not hired", "5-hired-or-not-hired.mp4",
     "The practical test, Send to Training, On hold, Not selected, and closing the Job."),
    ("6", "From Training to hired", "6-from-training-to-hired.mp4",
     "What happens in Training until the hire is confirmed."),
]
_FILES = {number: filename for number, _title, filename, _text in VIDEOS}


def items():
    return [{"number": n, "title": t, "text": d} for n, t, _f, d in VIDEOS]


def serve(documents, number: str):
    filename = _FILES.get(number)
    if filename is None:
        abort(404)
    if getattr(documents, "kind", None) == "S3":
        url = documents.client.generate_presigned_url(
            "get_object", Params={"Bucket": documents.bucket, "Key": HELP_PREFIX + filename},
            ExpiresIn=LINK_SECONDS)
        return redirect(url, code=302)
    folder = os.path.join(getattr(documents, "upload_dir", ""), "help-videos")
    if not os.path.isfile(os.path.join(folder, filename)):
        abort(404)
    return send_from_directory(folder, filename, mimetype="video/mp4", conditional=True)
