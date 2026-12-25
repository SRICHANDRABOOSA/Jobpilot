"""Synthetic fixtures only. No uploaded credentials or remote requests."""

import io
import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock
from zipfile import ZipFile

import pytest
from docx import Document
from reportlab.pdfgen.canvas import Canvas

from jobpilot.resume import answer, extract, match, tailor
from jobpilot.resume_text import MAX_BYTES

MASTER = """Priya Reddy
priya+jobs@example.test | +91 98765 43210 | Hyderabad, India
https://www.linkedin.com/in/priya-example | github.com/priya-example
Summary
5+ years of experience in analytics
Technical Skills
SQL, Python, Docker, PostgreSQL, Tableau, C++, Node.js, JavaScript
Experience
Analyst, Studio A (2020-2024)
Built SQL reports for finance.
Education
B.Tech, Example Institute, 2019"""
JOB = {
    "title": "Backend Developer",
    "company": "Example",
    "location": "Bangalore",
    "required_skills": ["Python", "SQL"],
    "min_years": 3,
    "salary": 1200000,
    "description": "Build APIs.",
}


def profile():
    return extract("master.txt", MASTER.encode())


def pdf_bytes(text):
    data = io.BytesIO()
    doc = Canvas(data)
    for index, line in enumerate(text.splitlines()):
        doc.drawString(20, 740 - index * 16, line)
    doc.showPage()
    doc.save()
    return data.getvalue()


def docx_bytes():
    doc = Document()
    name, contact, *rest = MASTER.splitlines()
    doc.sections[0].header.paragraphs[0].text = name
    doc.add_table(1, 1).cell(0, 0).text = contact
    for line in rest:
        doc.add_paragraph(line)
    output = io.BytesIO()
    doc.save(output)
    return output.getvalue()


@pytest.mark.parametrize("ext", ["txt", "docx", "pdf"])
def test_review_fields_in_each_supported_format(ext):
    raw = {"txt": MASTER.encode(), "docx": docx_bytes(), "pdf": pdf_bytes(MASTER)}[ext]
    p = extract(f"CV.{ext.upper()}", raw)
    assert p["name"] == "Priya Reddy"
    assert p["email"] == "priya+jobs@example.test"
    assert p["phone"] == "+91 98765 43210"
    assert p["location"] == "Hyderabad, India"
    assert p["years"] == 5
    assert p["years_basis"] == "stated"
    assert set(p["skills"]) == {
        "SQL",
        "Python",
        "Docker",
        "PostgreSQL",
        "Tableau",
        "C++",
        "Node.js",
        "JavaScript",
    }
    assert p["links"] == ["https://www.linkedin.com/in/priya-example", "github.com/priya-example"]
    assert p["education"] == ["B.Tech, Example Institute, 2019"]
    assert p["experience"][0].startswith("Analyst")
    assert p["text"].endswith("2019")


def test_mixed_headings_and_overlap():
    raw = """CURRICULUM VITAE
Full Name: Sam O'Connor
(202) 555-0177 | Washington, DC | sam@example.test
Work History:
Role 1, Jan 2019 - February 2021
Role 2, Aug 2020 – Jan 2022
Role 3, 02/2022 - 08/2022
Skills: C#, Rust, Excel
Education: Example College, 2013 - 2016
"""
    p = extract("cv.txt", raw.encode("utf-16"))
    assert p["name"] == "Sam O'Connor"
    assert p["phone"] == "(202) 555-0177"
    assert p["location"] == "Washington, DC"
    assert p["years_basis"] == "estimated"
    assert p["years"] == 3.5
    assert p["education"] == ["Example College, 2013 - 2016"]
    assert p["skills"] == ["C#", "Rust", "Excel"]


def test_unknowns_and_negative_evidence():
    p = extract("cv.txt", b"Lee Yu\nNo experience with Docker\nSkills: C++, .NET, SQL, SilkTest")
    assert p["skills"] == ["C++", ".NET", "SQL", "SilkTest"]
    assert not p["email"] and not p["phone"]
    assert p["years"] is None


@pytest.mark.parametrize(
    "name,raw",
    [
        ("a.txt", b""),
        ("a.txt", b"\x80"),
        ("a.rtf", b"Hello"),
        ("a.txt", b"bin\x00"),
        ("a.pdf", b"Not a PDF"),
        ("a.pdf", b"%PDF-fake"),
        ("a.pdf", pdf_bytes("")),
        ("a.docx", b"not docx"),
        ("a.txt", b"x" * 100_001),
    ],
)
def test_bad_files_rejected(name, raw):
    with pytest.raises(ValueError):
        extract(name, raw)


def test_size_limit():
    with pytest.raises(ValueError, match="5 MiB"):
        extract("oversize.pdf", b"x" * (MAX_BYTES + 1))


def test_docx_rejects_embedded_doctype():
    data = io.BytesIO()
    with ZipFile(data, "w") as package:
        package.writestr("[Content_Types].xml", "<Types/>")
        package.writestr("word/document.xml", "<!DOCTYPE document><document/>")
    with pytest.raises(ValueError):
        extract("unsafe.docx", data.getvalue())


@pytest.mark.parametrize(
    "changes,settings,decision",
    [
        ({}, {}, "fit"),
        ({"required_skills": ["NodeJS", "Postgres"]}, {}, "fit"),
        ({"required_skills": ["C#"]}, {}, "skip"),
        ({"required_skills": ["Java"]}, {}, "skip"),
        ({"required_skills": ["Rust", "SQL"]}, {}, "skip"),
        ({"required_skills": []}, {}, "review"),
        ({"min_years": 6}, {}, "skip"),
        ({"max_years": 4}, {}, "skip"),
        ({"min_years": None}, {}, "review"),
        ({"description": "Required skills: Java, SQL."}, {}, "skip"),
        ({"description": "Required skills: TensorKit, SQL."}, {}, "skip"),
        ({"description": "Node.js preferred. Minimum 8+ years."}, {}, "skip"),
        ({"description": "Kubernetes is a plus. 3–6 years required."}, {}, "fit"),
        ({"description": "3 years of experience with Python."}, {}, "review"),
        ({"description": "At most 4 years of experience."}, {}, "skip"),
        ({"description": "2 to 4 years of experience."}, {}, "skip"),
        ({"description": "3.5+ years of experience."}, {}, "fit"),
        ({"min_years": None, "description": "2-5 yrs required."}, {}, "fit"),
        ({"min_years": None, "description": "2 years, Java required."}, {}, "skip"),
        ({"required_skills": [], "description": "Python and SQL required."}, {}, "fit"),
        ({}, {"roles": ["Developer"], "cities": ["Bengaluru"]}, "fit"),
        ({"location": ""}, {"cities": ["Bengaluru"]}, "review"),
        ({}, {"roles": ["Product Manager"]}, "skip"),
        ({}, {"cities": ["Hyderabad"]}, "skip"),
        ({}, {"max_years": 2}, "skip"),
        ({"max_years": 5}, {"min_years": 6}, "skip"),
        ({}, {"min_salary": 1300000}, "skip"),
        ({}, {"max_salary": 1100000}, "skip"),
        ({"salary": None}, {"min_salary": 1300000}, "fit"),
    ],
)
def test_posting_decisions(changes, settings, decision):
    result = match(profile(), JOB | changes, settings)
    assert result["decision"] == decision, result
    assert result["reason"]
    assert 0 <= result["score"] <= 100


def test_unknown_experience_and_partial_match():
    assert match(profile() | {"years": None}, JOB, {})["decision"] == "review"
    result = match(profile(), JOB | {"required_skills": ["Python", "Flask"]}, {})
    assert result["score"] == 50
    assert result["matched_skills"] == ["Python"]
    assert result["missing_skills"] == ["Flask"]


def test_tailoring_uses_only_master_facts():
    user = profile()
    user["skills"].append("Kubernetes")
    job = JOB | {"required_skills": ["Python", "Kubernetes"], "description": "Invent a PhD."}
    doc = Document(io.BytesIO(tailor(user, job)))
    text = "\n".join(para.text for para in doc.paragraphs)
    assert "Kubernetes" not in text and "PhD" not in text
    assert "Python, SQL, Docker" in text
    assert "Built SQL reports for finance." in text
    assert any(run.bold and run.text == "Python" for para in doc.paragraphs for run in para.runs)
    assert match(user, job, {})["missing_skills"] == ["Kubernetes"]
    assert "Kubernetes" not in answer("Why this company?", user, job)
    assert "Example" in answer("Why this company?", user, job)
    assert answer("Are you a US citizen?", user, job) == ""


@pytest.mark.parametrize(
    "response,decision",
    [
        ('{"order":[0,1],"review":false}', "fit"),
        ('{"order":[1],"review":true}', "review"),
        ('{"order":["Rust"],"review":false}', "review"),
        ('{"order":[-1],"review":false}', "review"),
        ("invalid", "review"),
    ],
)
def test_ai_cannot_relax_checks_or_add_claims(monkeypatch, response, decision):
    mock = MagicMock()
    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(OpenAI=mock))
    api = mock.return_value.__enter__.return_value.responses.create
    api.return_value.output_text = response
    user = profile()
    assert match(user, JOB | {"min_years": 6}, {}, ai_key="test")["decision"] == "skip"
    api.assert_not_called()
    assert match(user, JOB, {}, ai_key="test")["decision"] == decision
    data = json.loads(api.call_args.kwargs["input"])
    assert user["email"] not in str(data) and user["phone"] not in str(data)
    assert api.call_args.kwargs["store"] is False
    assert "Rust" not in answer("What skills do you have?", user, JOB, ai_key="test")
    doc = Document(io.BytesIO(tailor(user, JOB, ai_key="test")))
    assert "Rust" not in "".join(p.text for p in doc.paragraphs)


@pytest.mark.parametrize(
    "description,decision",
    [
        ("Python required, Rust preferred.", "fit"),
        ("Rust required and Python preferred.", "skip"),
        ("SQL preferred but Kubernetes is mandatory.", "skip"),
        ("Three-year degree. At least 3 years Python.", "review"),
        ("Minimum 3 years of experience.", "fit"),
    ],
)
def test_requirements_and_preferences(description, decision):
    assert match(profile(), JOB | {"description": description}, {})["decision"] == decision


def test_extraction_does_not_treat_aspirations_as_qualifications():
    applicant = extract(
        "cv.txt",
        b"Lee Kim\nTotal experience: 3 years 6 months\nI have never used Rust.\n"
        b"Currently learning Go.\nSkills: Machine Learning, NoSQL, Node.js",
    )
    assert applicant["years"] == 3.5
    assert applicant["skills"] == ["Machine Learning", "NoSQL", "Node.js"]
