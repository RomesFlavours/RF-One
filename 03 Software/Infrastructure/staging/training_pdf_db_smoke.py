"""Transaction-rolled-back integration test of imported course and editor save on staging DB."""
import json
import os
from sqlalchemy import select
from db import SessionFactory
from rfone_data_store import models as m
from rfone_data_store.training import courses

def run():
    if os.environ.get("RFONE_STAGING_MODE") != "management":
        raise RuntimeError("Training smoke must only run in staging")
    name = "Server Reference Guide — Mount Dora"
    with SessionFactory() as db:
        pill = db.scalar(select(m.TrainingPill).where(m.TrainingPill.title == name))
        if pill is None:
            raise AssertionError("Imported course not found")
        course = db.get(m.TrainingCourse, pill.id)
        if course is None or course.active_version is not None or not course.draft_json:
            raise AssertionError("Course must remain an unpublished draft")
        data = json.loads(course.draft_json)
        if len(data.get("lessons", [])) != 15:
            raise AssertionError("Course does not have exactly 15 editable lessons")
        if any(x.get("kind") != "text" or not x.get("text") for x in data["lessons"]):
            raise AssertionError("Incomplete or noneditable imported lesson")
        pid = pill.id
        before = course.edit_revision
        courses.save(db, pill_id=pill.id, edit_revision=before,
            title=data["title"], description=data["description"],
            objective=data["objective"], lessons=data["lessons"],
            uploads=[], publish=False)
        if course.edit_revision != before + 1 or not course.draft_json:
            raise AssertionError("Draft edit did not update in the session")
        if json.loads(course.draft_json)["lessons"] != data["lessons"]:
            raise AssertionError("Draft save changed chapter content")
        db.rollback()
        with SessionFactory() as second:
            again = second.get(m.TrainingCourse, pill.id)
            if again.active_version is not None or again.edit_revision != before:
                raise AssertionError("The rolled-back test changed staging course state")
    print("STAGING_EDITOR_SMOKE_OK course_id=%d lessons=15 draft_save_rollback=ok" % pid, flush=True)
