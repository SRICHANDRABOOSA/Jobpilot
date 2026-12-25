"""Render adjacent jobs at the same company independently without editing the résumé."""

from io import BytesIO

from bs4 import BeautifulSoup

from jobpilot import db, resume
from jobpilot.engine import Engine
from jobpilot.web import create_app

EXPERIENCE = [
    "Example Labs | Chennai, India",
    "June 2025 - Present | AI Engineer",
    "• Built Python APIs.",
    "• Led deployment reviews.",
    "January 2024 - May 2025 | Junior AI Engineer (1 year 5 months)",
    "• Cleaned training data.",
    "• Tested <script>alert(1)</script> & markup.",
]


def test_same_employer_has_distinct_roles_and_bullets():
    source = EXPERIENCE.copy()
    current, junior = resume.experience_sections(source)
    assert source == EXPERIENCE
    assert "Example Labs" in current["company"]
    assert current["company"] == junior["company"]
    assert current["role"] == "AI Engineer"
    assert "June 2025" in current["dates"] and "Present" in current["dates"]
    assert current["lines"] == EXPERIENCE[2:4]
    assert "Junior AI Engineer" in junior["role"]
    assert "January 2024" in junior["dates"] and "May 2025" in junior["dates"]
    assert "1 year 5 months" in junior["role"] + junior["dates"]
    assert junior["lines"] == EXPERIENCE[5:]


def test_approved_profile_displays_each_role_safely_without_mutation(tmp_path):
    engine = Engine(tmp_path)
    app = create_app(engine=engine)
    app.testing = True
    client = app.test_client()
    client.get("/profile")
    with client.session_transaction() as session:
        csrf = session["csrf"]
    header = "Sam Rao\nsam@example.org\nSkills: Python\nExperience\n"
    raw = (header + "\n".join(EXPERIENCE)).encode()
    response = client.post(
        "/profile/upload",
        data={"csrf": csrf, "resume": (BytesIO(raw), "roles.txt")},
        follow_redirects=True,
    )
    draft = BeautifulSoup(response.get_data(as_text=True), "html.parser")
    form = draft.select_one('form[action="/profile/review"]')
    assert form
    values = {f["name"]: f.get("value", f.get_text()) for f in form.select("input,textarea")}
    assert values["experience"].splitlines() == EXPERIENCE
    assert client.post("/profile/review", data=values).status_code == 302

    with engine.opened() as conn:
        before = db.profile(conn)
        assert before["data"]["experience"] == EXPERIENCE
    page = client.get("/profile")
    assert page.status_code == 200
    html = BeautifulSoup(page.get_data(as_text=True), "html.parser")
    current, junior = html.select("[data-experience-entry]")
    current_text, junior_text = (node.get_text(" ", strip=True) for node in (current, junior))
    assert "AI Engineer" in current_text and "June 2025" in current_text
    assert "Built Python APIs." in current_text and "Led deployment reviews." in current_text
    assert "Junior AI Engineer" not in current_text and "Cleaned training data." not in current_text
    assert "Junior AI Engineer" in junior_text and "1 year 5 months" in junior_text
    assert "January 2024" in junior_text and "May 2025" in junior_text
    assert "Cleaned training data." in junior_text and "Built Python APIs." not in junior_text
    assert "<script>alert(1)</script> & markup." in junior_text
    assert not junior.select("script")
    with engine.opened() as conn:
        assert db.profile(conn) == before
    assert client.get(f"/master/{before['id']}").data == raw


def test_internal_move_and_wrapped_achievements():
    lines = EXPERIENCE[:3] + ["continued on the next PDF line."] + EXPERIENCE[3:]
    current, junior = resume.experience_sections(lines)
    assert current["promotion"] == "June 2025"
    assert "promotion" not in junior
    assert len(current["blocks"]) == 2
    assert current["blocks"][0]["text"].endswith("next PDF line.")
    other = lines[:5] + ["Different company | Remote"] + lines[5:]
    current, junior = resume.experience_sections(other)
    assert current["company"] != junior["company"]
    assert "promotion" not in current


def test_tailored_docx_distinguishes_same_company_roles(tmp_path):
    profile = resume.extract("roles.txt", ("Ari Kim\nExperience\n" + "\n".join(EXPERIENCE)).encode())
    path = tmp_path / "tailored.docx"
    path.write_bytes(resume.tailor(profile, {"title": "Engineer"}))
    positions = [
        "".join(text for text, _ in runs) for style, runs in resume.preview(path) if style == "role"
    ]
    assert positions == [EXPERIENCE[1], EXPERIENCE[4]]
