"""Extract draft profiles and create résumés from existing text and skills."""

import calendar
import itertools
import re
from datetime import date
from io import BytesIO

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

from .matching import YEARS, match, relevant, scan_skills, unique
from .resume_text import read_text

__all__ = ["answer", "experience_sections", "extract", "match", "preview", "tailor"]

EMAIL = re.compile(r"[\w.!#$%&'*+/=?^_~-]{1,64}@[\w.-]{1,253}\.[A-Za-z]{2,}\b")
PHONE = re.compile(r"(?<!\w)(?:\+\d{1,3}[\s.-]*)?\(?\d(?:[ \t().-]*\d){9,14}(?!\w)")
LINK = re.compile(r"(?i)\b(?:https?://|www\.|linkedin\.com/|github\.com/)[^\s|<>]+")
SECTIONS = {
    "skills": r"(?:key |core |technical |programming |professional |relevant )?skills?(?: & tools)?|"
    r"technologies|tools(?: & technologies)?|tech(?:nical)? stack|core competencies|"
    r"technical (?:expertise|proficiencies)|skill ?set|programming languages",
    "experience": r"(?:(?:relevant|work|professional|employment|industry|career|job) )?"
    r"(?:experience|history)|employment|work experience & projects",
    "education": r"education(?: & training)?|academic(?: qualifications?| background|s)|"
    r"educational (?:qualifications?|background)|qualifications?",
    "other": r"(?:professional |career |profile )?summary|profile|objective|"
    r"(?:personal |key |academic )?projects?|awards|certifications?|languages|"
    r"publications|interests|achievements|volunteering|references|contact(?: details)?",
}
UNCERTAIN = re.compile(
    r"\b(?:no|not|never|without|limited|seeking|interested in)\b|"
    r"(?<!machine )(?<!deep )\blearning (?=[a-z])",
    re.IGNORECASE,
)
MONTHS = {
    s.lower(): i for v in (calendar.month_name, calendar.month_abbr) for i, s in enumerate(v) if i
} | {"sept": 9}
DATE = r"(?:(?:[A-Za-z]{3,9}\.? +|\d{1,2}[/.-]))?(?:19|20)\d\d"
DATES = re.compile(
    rf"\b({DATE})\s*(?:[-–—]|to)\s*({DATE}|present|current|now|till date)\b", re.IGNORECASE
)
CITY = re.compile(
    r"\b(?:Bengaluru|Bangalore|Hyderabad|Visakhapatnam|Pune|Chennai|Mumbai|Navi Mumbai|New Delhi|"
    r"Delhi|Gurgaon|Gurugram|Noida|Kolkata|Kochi|Ahmedabad|Jaipur|Indore|Chandigarh|Mysore|"
    r"San Francisco|San Jose|New York|Seattle|Boston|Austin|Chicago|Los Angeles|Dallas|Atlanta|"
    r"Denver|Houston|London|Toronto|Remote)\b",
    re.IGNORECASE,
)


def _section(line):
    title, _, body = line.partition(":")
    for key, pattern in SECTIONS.items():
        if re.fullmatch(pattern, title.strip(" .-–"), re.IGNORECASE):
            return key, body.strip()
    return "", line


def _sections(lines):
    sections = {key: [] for key in SECTIONS}
    current = "other"
    for line in lines:
        heading, text = _section(line)
        current = heading or current
        if text:
            sections[current].append(text)
    return sections


_BULLET = re.compile(r"^[-•*▪●]\s*")
_DURATION = re.compile(r"\s+(\(\d+\s+(?:years?|yrs?|months?|mos?)[^()]*\))$", re.IGNORECASE)


def _role_header(line):
    """Recognize a dated position, never a date mentioned inside an achievement."""
    if "|" not in line or _BULLET.match(line):
        return None
    fields = [part.strip() for part in line.split("|")]
    if len(fields) not in (2, 3) or not all(fields):
        return None
    for i, field in enumerate(fields):
        if DATES.fullmatch(field):
            dates = fields.pop(i)
            role = fields[0]
            if duration := _DURATION.search(role):
                dates += " " + duration[1]
                role = role[: duration.start()]
            return role, dates, fields[1] if len(fields) == 2 else ""
    return None


def experience_sections(lines):
    """Group positions under their employer while retaining source order and wording."""
    entries = []
    company = ""
    for i, raw in enumerate(lines):
        line = raw.strip()
        if not line:
            continue
        header = _role_header(line)
        if (
            not header
            and not _BULLET.match(line)
            and "|" in line
            and i + 1 < len(lines)
            and _role_header(lines[i + 1])
        ):
            company = line
            continue
        if header:
            role, dates, employer = header
            company = employer or company
            entries.append({"company": company, "role": role, "dates": dates, "lines": []})
        else:
            if not entries:
                entries.append({"company": "", "role": "", "dates": "", "lines": []})
            entries[-1]["lines"].append(raw)

    for entry in entries:
        # A PDF often expresses one bullet as several lines. Reflow only in the UI.
        blocks = []
        for line in entry["lines"]:
            marker = _BULLET.match(line)
            if marker:
                blocks.append({"bullet": True, "text": line[marker.end() :]})
            elif blocks and blocks[-1]["bullet"]:
                blocks[-1]["text"] += " " + line
            else:
                blocks.append({"bullet": False, "text": line})
        entry["blocks"] = blocks

    for left, right in itertools.pairwise(entries):
        if not left["company"] or left["company"] != right["company"]:
            continue
        for first, second in ((left, right), (right, left)):
            if first["role"].casefold() != "junior " + second["role"].casefold():
                continue
            old, new = DATES.match(first["dates"]), DATES.match(second["dates"])
            if old and new and _month_index(old[2]) + 1 == _month_index(new[1]):
                second["promotion"] = new[1]
    return entries


def _location(lines):
    for line in lines[:12]:
        explicit = re.search(
            r"\b(?:(?:location|address|city)\s*[:\-]|based in )\s*([^|•;\t]{1,100})", line, re.IGNORECASE
        )
        if explicit:
            return explicit[1].strip()
    for line in lines[:8]:
        for chunk in re.split(r"[|•;\t]|\s{2,}", line):
            chunk = chunk.strip(" 📍")
            # Recognize common "City, ST" and "City, State, Country" contact blocks.
            if re.fullmatch(
                r"[^\W\d_][\w .'-]{1,42},\s*(?:[A-Z]{2}|India|United States|USA|UK|"
                r"Canada|[A-Za-z ]{2,24},\s*(?:India|USA))(?:\s+\d{5,6})?",
                chunk,
            ):
                return chunk
            if city := CITY.fullmatch(chunk.split(",")[0]):
                return chunk if len(chunk) < 65 else city.group()
            if (PHONE.search(chunk) or EMAIL.search(chunk)) and (city := CITY.search(chunk)):
                return city.group()
    return ""


def _name(lines):
    for line in lines[:8]:
        value = re.split(r"[|•;\t]|\s{2,}|\s[-–—]\s", line)[0].strip()
        value = re.sub(r"(?i)^(?:full )?name\s*:\s*", "", value)
        if (
            _section(value)[0]
            or CITY.fullmatch(value)
            or re.search(
                r"(?i)\b(?:résumé|resume|curriculum vitae|CV|engineer|developer|analyst|consultant|"
                r"designer|manager|architect|scientist|specialist|intern|phone|email)\b",
                value,
            )
        ):
            continue
        if 1 <= len(value.split()) <= 6 and re.fullmatch(r"[^\W\d_][^\d@|:/,]{1,64}", value):
            return value
    return ""


def _month_index(value):
    today = date.today()
    if not value[-4:].isdigit():
        return today.year * 12 + today.month
    prefix = value[:-4].strip(" /.-").lower()
    month = int(prefix) if prefix.isdigit() else MONTHS.get(prefix, 1)
    return int(value[-4:]) * 12 + month


def _years(text, jobs):
    for m in YEARS.finditer(text):
        before, after = text[max(0, m.start() - 35) : m.start()], text[m.end() : m.end() + 65]
        extra = re.match(r"\s*(?:and\s+)?([1-9]|1[01])\s+(?:months?|mos?)\b", after, re.IGNORECASE)
        if extra:
            after = after[extra.end() :]
        if (
            not m[3]
            and float(m[2]) <= 75
            and (
                re.search(
                    r"(?i)\b(?:experience|experience of|experience[: ]+|worked for|total)\s*[:\-]?\s*$",
                    before,
                )
                or re.match(
                    r"(?i)^\s*(?:of\s+)?(?:(?:relevant|professional|industry|total|work|hands-on|"
                    r"software development|IT)\s+)*(?:experience|exp\b|as\b|working\b|in\b)",
                    after,
                )
                or re.search(r"(?i)\byoe\b", m.group())
            )
        ):
            duration = float(m[2]) + (int(extra[1]) / 12 if extra else 0)
            return round(duration, 2), "stated"
    # Union intervals in the work history so concurrent roles count only once.
    today = _month_index("present")
    spans = sorted(
        (_month_index(m[1]), _month_index(m[2])) for line in jobs for m in DATES.finditer(line)
    )
    months = end = 0
    for start, stop in spans:
        if start < stop <= today + 1:
            months += max(0, stop - max(start, end))
            end = max(end, stop)
    return (int(months * 10 / 12) / 10, "estimated") if months else (None, "unknown")


def _skills(lines, sections):
    result = []
    for line in sections["skills"]:
        for candidate in re.split(
            r"[,;|•]|\s+and\s+|\s+/\s+", line.split(":", 1)[-1], flags=re.IGNORECASE
        ):
            candidate = candidate.strip(" \t-•").rstrip(".")
            if (
                candidate
                and len(candidate) <= 48
                and len(candidate.split()) <= 5
                and not EMAIL.search(candidate)
                and not PHONE.search(candidate)
                and not YEARS.search(candidate)
                and not DATES.search(candidate)
                and not LINK.search(candidate)
                and not UNCERTAIN.search(candidate)
            ):
                known = scan_skills(candidate)
                if len(known) > 1:
                    result.extend(known)
                else:
                    result.append(candidate)
    for line in lines:
        if not EMAIL.search(line) and not LINK.search(line) and not UNCERTAIN.search(line):
            result.extend(scan_skills(line))
    return unique(result)[:150]


def extract(filename: str, data: bytes) -> dict:
    """Extract fields for review. Empty values mean the résumé did not provide clear evidence."""
    text = read_text(filename, data)
    lines = text.splitlines()
    sections = _sections(lines)
    years, basis = _years(text, sections["experience"])
    email = EMAIL.search(text)
    phone = next(
        (p.group() for line in lines for p in PHONE.finditer(line) if not DATES.search(line)), ""
    )
    links = list(dict.fromkeys(link.rstrip(".,;)") for link in LINK.findall(text)))
    return {
        "name": _name(lines),
        "email": email.group() if email else "",
        "phone": phone,
        "location": _location(lines),
        "links": links,
        "skills": _skills(lines, sections),
        "years": years,
        "years_basis": basis,
        "education": sections["education"],
        "experience": sections["experience"],
        "text": text,
    }


def _document():
    doc = Document()
    doc.core_properties.author = ""
    doc.core_properties.comments = ""
    page = doc.sections[0]
    page.page_width, page.page_height = Inches(8.5), Inches(11)
    page.top_margin = page.bottom_margin = page.left_margin = page.right_margin = Inches(1)
    for name, size in (
        ("Normal", 12),
        ("Title", 18),
        ("Heading 1", 15),
        ("Heading 2", 12),
        ("List Bullet", 12),
    ):
        style = doc.styles[name]
        style.font.name = "Times New Roman"
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor(0, 0, 0)
        style.font.bold = name in ("Heading 1", "Heading 2", "Title")
        for fonts in style.element.xpath("./w:rPr/w:rFonts"):
            for key in list(fonts.attrib):
                if "theme" in key.lower():
                    del fonts.attrib[key]
        fmt = style.paragraph_format
        fmt.line_spacing = 1.1
        fmt.space_before = Pt(12 if name == "Heading 1" else 8 if name == "Heading 2" else 0)
        fmt.space_after = Pt(6)
        fmt.keep_with_next = name in ("Heading 1", "Heading 2", "Title")
    for border in doc.styles["Title"].element.xpath("./w:pPr/w:pBdr/w:bottom"):
        border.set(qn("w:val"), "nil")
    return doc


def tailor(profile: dict, job: dict, *, ai_key=None) -> bytes:
    """Reorder and emphasize source skills without asking a model to write facts."""
    lines = (profile.get("text") or "").splitlines()
    if not lines:
        raise ValueError("A master résumé is required.")
    doc = _document()
    skills = relevant(profile, job, ai_key, "Rank skills for résumé")
    original_skills = {s.lower() for s in profile.get("skills", [])}
    focus = (
        re.compile(
            r"(?<![\w+#])(?:" + "|".join(re.escape(s) for s in skills) + r")(?![\w+#])", re.IGNORECASE
        )
        if skills
        else None
    )
    section = None
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if line == profile.get("name"):
            doc.add_heading(line, 0)
            continue
        heading, text = _section(line)
        if heading:
            section = heading
            doc.add_heading(line.partition(":")[0].strip(), 1)
        if not text:
            continue
        if section == "experience" and _role_header(text):
            doc.add_heading(text, 2)
            continue
        if section == "skills" and focus and "," in text and ":" not in text:
            items = [s.strip() for s in text.split(",")]
            if all(s.lower() in original_skills for s in items):
                rank = {s.lower(): i for i, s in enumerate(skills)}
                items.sort(key=lambda s: rank.get(s.lower(), len(skills)))
                text = ", ".join(items)
        bullet = re.match(r"^[-•*]\s+", text)
        if bullet:
            text = text[bullet.end() :]
        para = doc.add_paragraph(style="List Bullet" if bullet else "Normal")
        start = 0
        if focus:
            for m in focus.finditer(text):
                if m.start() > start:
                    para.add_run(text[start : m.start()])
                para.add_run(m.group()).bold = True
                start = m.end()
        if start < len(text):
            para.add_run(text[start:])
    output = BytesIO()
    doc.save(output)
    return output.getvalue()


def preview(path):
    """Read the saved application document, including its original skill emphasis."""
    styles = {"Title": "title", "Heading 1": "heading", "Heading 2": "role", "List Bullet": "bullet"}
    try:
        document = Document(path)
        return [
            (
                styles.get(p.style.name, "role" if _role_header(p.text) else "text"),
                [(run.text, bool(run.bold)) for run in p.runs],
            )
            for p in document.paragraphs
            if p.text.strip()
        ]
    except Exception:  # noqa: BLE001 - a missing or corrupt artifact must not hide the job record.
        return []


def answer(question: str, profile: dict, job: dict, *, ai_key=None) -> str:
    """Only draft answers for recognized fit questions. Unknown answers stay empty."""
    question = question.casefold().strip().rstrip("?.!")
    if not re.fullmatch(
        r"(?:why (?:this (?:company|role|position|job)|(?:do you want to (?:work|join)|"
        r"are you interested in) (?:here|us|this (?:company|role|position|job))|"
        r"should we hire you)|what (?:relevant )?skills do you (?:have|bring))",
        question,
    ):
        return ""
    skills = relevant(profile, job, ai_key, "Rank skills for a " + question + " answer")[:3]
    if not skills:
        return ""
    names = skills[0] if len(skills) == 1 else ", ".join(skills[:-1]) + " and " + skills[-1]
    if question.startswith("what"):
        return f"My relevant skills include {names}."
    return f"The {job['title']} role at {job['company']} would let me apply my skills in {names}."
