"""Parser tests against text shaped like real Classroom pages (names made up).

When Google changes the site, capture the new innerText of the broken part, add it here, and fix
the parser until the test passes.
"""

from datetime import date

from classroom_mcp import files, scrape

TODAY = date(2026, 12, 6)


def test_ids_round_trip():
    assert scrape.encode_id("123456789012") == "MTIzNDU2Nzg5MDEy"
    assert scrape.decode_id("MTIzNDU2Nzg5MDEy") == "123456789012"
    assert scrape.course_id_from("https://classroom.google.com/u/0/c/MTIzNDU2Nzg5MDEy/a/xyz/details") == "MTIzNDU2Nzg5MDEy"
    assert scrape.course_id_from("https://classroom.google.com/u/0/w/MTIzNDU2Nzg5MDEy/t/all") == "MTIzNDU2Nzg5MDEy"
    assert scrape.course_id_from("123456789012") == "MTIzNDU2Nzg5MDEy"


def test_parse_date():
    assert scrape.parse_date("Due Nov 28, 12:25 AM", TODAY) == "2026-11-28"
    assert scrape.parse_date("Saturday, Jan 9", TODAY) == "2027-01-09"  # closest year
    assert scrape.parse_date("Posted Aug 12, 2025", TODAY) == "2025-08-12"
    assert scrape.parse_date("Yesterday", TODAY) == "2026-12-05"
    assert scrape.parse_date("10:30 AM", TODAY) == "2026-12-06"
    assert scrape.parse_date("No due date", TODAY) is None


def test_parse_todo():
    raw = [
        {"section": "No due date", "href": "/u/0/c/QUFB/a/QkJC/details", "course_id": "QUFB", "part": "a",
         "item_id": "QkJC", "text": "assignment\n\nWarmup Assignment\n\nBig Data 2026\n\nPosted Wednesday, Aug 12\n"},
        {"section": "Earlier", "href": "/u/0/c/QUFB/mc/Q0ND/details", "course_id": "QUFB", "part": "mc",
         "item_id": "Q0ND", "text": "live_help\n\nPick a tutorial slot.\n\nBio ML\n\nSaturday, Nov 28\n\nNot accepting work"},
    ]
    a, q = scrape.parse_todo(raw)
    assert a["title"] == "Warmup Assignment" and a["course"] == "Big Data 2026" and a["kind"] == "assignment"
    assert a["accepting_work"] and a["link"] == "https://classroom.google.com/u/0/c/QUFB/a/QkJC/details"
    assert q["kind"] == "question" and q["accepting_work"] is False and q["date_text"] == "Saturday, Nov 28"


def test_parse_announcement_and_notice():
    ann = {"id": "100000000002", "links": [
        {"href": "https://drive.google.com/file/d/1abcDEF/view?usp=classroom_web", "text": "SEATING.xlsx"},
        {"href": "https://drive.google.com/file/d/1abcDEF/view?usp=classroom_web", "text": "SEATING.xlsx"}],
        "text": "Post by Prof X\nProf X\nCreated Nov 28\nNov 28 (Edited Dec 2)\nmore_vert\nMore options\n"
                "CHECK YOUR SEAT.\nDear All,\nThe exam is on 03/12.\nSEATING.xlsx\nMicrosoft Excel\n"
                "2 class comments\nAdd comment\nAdd comment"}
    p = scrape.parse_post(ann, "QUFB")
    assert p["kind"] == "announcement" and p["author"] == "Prof X" and p["edited"] == "Dec 2"
    assert p["text"].startswith("CHECK YOUR SEAT.") and "The exam is on 03/12." in p["text"]
    assert "SEATING.xlsx" not in p["text"] and p["class_comments"] == 2
    assert p["attachments"] == [{"title": "SEATING.xlsx",
                                 "link": "https://drive.google.com/file/d/1abcDEF/view?usp=classroom_web"}]

    notice = {"id": "100000000003", "links": [],
              "text": 'assignment\nAssignment: "Quiz 05"\nTA Y posted a new assignment: Quiz 05\n'
                      "Created Nov 21\nNov 21\nmore_vert\nMore options"}
    n = scrape.parse_post(notice, "QUFB")
    assert n["kind"] == "assignment" and n["title"] == "Quiz 05" and n["author"] == "TA Y"
    assert n["link"].endswith("/c/QUFB/a/MTAwMDAwMDAwMDAz/details")


def test_parse_classwork():
    raw = [
        {"id": "100000000004", "type": "1", "topic": "Project",
         "text": "Completed Assignment\nassignment\nProject summary and plan\ncomment\n1\n1 comment\n"
                 "Due Oct 26, 11:59 PM\nmore_vert\nMore options"},
        {"id": "100000000005", "type": "5", "topic": None,
         "text": "Material\nbook\nOpenGL\nPosted Aug 19\nmore_vert\nMore options"},
        {"id": "100000000006", "type": "2", "topic": "Tutorial Timing",
         "text": "Question\nlive_help\nChoose a slot.\nNo due date\nmore_vert\nMore options"},
    ]
    a, m, q = scrape.parse_classwork(raw, "QUFB")
    assert a["title"] == "Project summary and plan" and a["status"] == "Completed Assignment"
    assert a["class_comments"] == 1 and a["due"] is not None and a["topic"] == "Project"
    assert m["kind"] == "material" and m["title"] == "OpenGL" and m["topic"] == "No topic" and m["status"] is None
    assert m["link"].endswith("/c/QUFB/m/MTAwMDAwMDAwMDA1/details")
    assert q["kind"] == "question" and q["date_text"] == "No due date"


def test_parse_my_work():
    raw = [
        {"id": "100000000001", "type": "1", "text": "Lab8: Texture Mapping\nattach_file\n1\n1 submission attachment\n"
                                                   "Due Nov 6, 2:15 PM\n10 points out of possible 10\n10\n/10\nEstigfend"},
        {"id": "1", "type": "1", "text": "Quiz 05\nNo due date\n0 points out of possible 5\n0\n/5\nNot turned in\nEstigfend"},
        {"id": "2", "type": "1", "text": "Lab0\nattach_file\n1\n1 submission attachment\nDue Aug 14, 2:00 PM\nTurned in"},
    ]
    lab, quiz, lab0 = scrape.parse_my_work(raw, "QUFB")
    assert lab["grade"] == 10 and lab["max_points"] == 10 and lab["status"] == "Graded" and lab["attachments"] == 1
    assert quiz["status"] == "Not turned in" and quiz["grade"] == 0 and quiz["due"] is None
    assert lab0["status"] == "Turned in" and lab0["grade"] is None


def _details(title, text, files_, panel=None):
    return {"title": f"{title} - Classroom", "nav": "Main Menu\nClassroom\nComputer Graphics\nMonsoon 2026",
            "text": text, "files": files_, "panel": panel}


def test_parse_item_graded_with_files():
    f = [{"href": "https://drive.google.com/file/d/1F0/view", "text": "lab8.zip\nCompressed archive"},
         {"href": "https://drive.google.com/file/d/1Qt/view", "text": "lab8.pdf\nPDF"}]
    text = ("Computer Graphics\nMonsoon 2026\nassignment\nLab8: Texture Mapping\nmore_vert\nMore options\n"
            "TA Z\n•\nNov 6 (Edited Nov 6)\n10\n/10\n10 points out of possible 10\n|\nDue Nov 6, 2:15 PM\n"
            "lab8.zip\nCompressed archive\nlab8.pdf\nPDF\nYour work\nGraded\nmine.zip\nCompressed archive\n"
            "Resubmit\nWork cannot be turned in after the due date\nPrivate comments\nClass comments")
    panel = {"text": "Your work\nGraded\nEstigfend\nmine.zip\nCompressed archive\nRemove mine.zip\nNo work attached\n"
                     "add\nAdd or create\nResubmit\nWork cannot be turned in after the due date\nNo private comments",
             "files": [{"href": "https://drive.google.com/file/d/1vW/view", "text": "mine.zip\nCompressed archive"}],
             "buttons": [{"label": "Remove mine.zip", "disabled": False}, {"label": "add Add or create", "disabled": False},
                         {"label": "Resubmit", "disabled": True}]}
    url = "https://classroom.google.com/u/0/c/QUFB/a/QkJC/details"
    d = scrape.parse_item(_details("Lab8: Texture Mapping", text, f, panel), url)
    assert d["title"] == "Lab8: Texture Mapping" and d["author"] == "TA Z" and d["grade"] == 10
    assert d["due_text"] == "Due Nov 6, 2:15 PM" and d["description"] == ""
    assert [a["title"] for a in d["attachments"]] == ["lab8.zip", "lab8.pdf"]
    assert d["attachments"][1]["type"] == "PDF"
    yw = d["your_work"]
    assert yw["state"] == "Graded" and yw["available_actions"] == [] and yw["disabled_actions"] == ["Resubmit"]
    assert yw["attachments"][0]["title"] == "mine.zip" and yw["has_private_comments"] is False
    assert any("cannot be turned in" in n for n in yw["notes"])


def test_parse_item_assigned_with_description():
    f = [{"href": "https://drive.google.com/file/d/1Sv/view", "text": "Guidelines.pdf\nPDF"}]
    text = ("Data Science\nassignment\nEndterm Project\nmore_vert\nMore options\nProf X\n•\nNov 24\n100 points\n"
            "Dear All,\nThe guidelines are attached.\nPresentations are on 9-12 December.\nGuidelines.pdf\nPDF\n"
            "Your work\nAssigned\nMark as done\nPrivate comments\n5 class comments\nStudent A • Nov 25\nQuestion?")
    panel = {"text": "Your work\nAssigned\nNo work attached\nAdd or create\nMark as done\nNo private comments",
             "files": [], "buttons": [{"label": "add Add or create", "disabled": False},
                                      {"label": "Mark as done", "disabled": False}]}
    d = scrape.parse_item(_details("Endterm Project", text, f, panel),
                          "https://classroom.google.com/u/0/c/QUFB/a/QkJC/details")
    assert d["max_points"] == 100 and d["posted"] == "Nov 24" and d["class_comments"] == 5
    assert d["description"] == "Dear All,\nThe guidelines are attached.\nPresentations are on 9-12 December."
    assert d["your_work"]["state"] == "Assigned" and d["your_work"]["available_actions"] == ["Mark as done"]


def test_identify_drive_links():
    assert files.identify("https://docs.google.com/document/d/1AbC_d-e/edit") == ("doc", "1AbC_d-e")
    assert files.identify("https://docs.google.com/presentation/d/XYZ/edit#slide=1") == ("slides", "XYZ")
    assert files.identify("https://docs.google.com/spreadsheets/u/1/d/S1/edit") == ("sheet", "S1")
    assert files.identify("https://drive.google.com/file/d/1AAAAbb/view?usp=classroom_web") == ("file", "1AAAAbb")
    assert files.identify("https://drive.google.com/open?id=1AAAAbbbbCCCCddddEEEEffff") == ("file", "1AAAAbbbbCCCCddddEEEEffff")
    assert files.identify("1AAAAbbbbCCCCddddEEEEffffGGGGhhh") == ("file", "1AAAAbbbbCCCCddddEEEEffffGGGGhhh")
