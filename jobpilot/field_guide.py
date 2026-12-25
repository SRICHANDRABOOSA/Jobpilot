"""Local field reference. Printed labels never authorize a browser selector or a submission."""

import json
import re
import secrets
from dataclasses import dataclass
from urllib.parse import urlsplit

from . import db

FORMS = {"general": "Common fields", "birlasoft": "Birlasoft", "turgon": "Turgon AI"}
STORE = "application_field_guide"


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    hint: str = ""
    review: bool = False
    manual: bool = False


def manual(key, label, hint):
    return Field(key, label, hint, review=True, manual=True)


def review(key, label, hint="Check this answer for the current application."):
    return Field(key, label, hint, review=True)


# Only these additional answers are eligible for a future explicitly mapped company form.
REUSABLE = {
    "first_name",
    "last_name",
    "country",
    "state_province",
    "postal_code",
    "permanent_city",
    "permanent_state",
    "current_company",
    "designation",
    "primary_skill",
    "secondary_skill",
    "education_level",
    "bachelor_institute",
    "bachelor_university",
    "linkedin_url",
    "github_url",
    "compensation_type",
    "compensation_currency",
    "minimum_join_days",
    "travel",
    "preferred_location",
}
# Never include these suggestions in automatically prepared packets.
CHECK_FIRST = {
    "prefix",
    "gender",
    "marital_status",
    "citizenship",
    "nationality",
    "authorization_status",
    "relevant_years",
    "relevant_months",
    "reason_for_change",
}
EDITABLE = REUSABLE | CHECK_FIRST
RESUME = manual(
    "resume_file", "Resume/CV", "Attach the right résumé for this job. Check the file before uploading."
)
LINKS = [Field("linkedin_url", "LinkedIn URL"), Field("github_url", "GitHub URL")]
CONTACT = [
    Field("name", "Full name"),
    Field("email", "Email"),
    Field("phone", "Phone", "Include the country code."),
    Field(
        "location", "Current location", "Use your home location even when the job is in another city."
    ),
]
EMPLOYER = Field("current_company", "Current company")
ADDRESS = [
    Field("address_line_1", "Address (Line 1)"),
    Field("address_line_2", "Address (Line 2)"),
    Field("country", "Country/Region"),
    Field("state_province", "State / Province"),
    Field("current_city", "City"),
    Field("postal_code", "Zip/Postal Code"),
]
PERMANENT = [
    Field("permanent_city", "Permanent Address-City"),
    Field("permanent_state", "Permanent Address-State"),
]
EDUCATION = [
    Field("bachelor_institute", "Institute Name", "Bachelor’s degree only."),
    Field(
        "bachelor_university",
        "University Name",
        "Degree-awarding university for your bachelor’s degree.",
    ),
]
QUALIFICATION = Field(
    "education_level", "Highest Education", "Choose the equivalent bachelor’s option if applicable."
)
DATE_OF_BIRTH = manual(
    "birth_date", "Date of birth", "Enter this directly on the employer’s site when required."
)
NATIONALITY = review("nationality", "Nationality")
CIVIL_STATUS = [
    review("citizenship", "Current Citizenship"),
    review("marital_status", "Marital Status"),
]
GENDER = review("gender", "Gender")
AUTHORIZATION = review(
    "authorization_status",
    "Work Authorization Status (Global)",
    "Check local eligibility and visa requirements.",
)
SKILLS = [
    Field("primary_skill", "Primary Skills (Global)"),
    Field("secondary_skill", "Secondary Skills (Global)"),
]
EXPERIENCE = [
    Field("total_years", "Total Experience (in years)"),
    Field("additional_months", "Additional Experience in Months (0 to 11)"),
]
PAY = [
    Field("compensation_type", "Expected compensation Type"),
    Field("compensation_currency", "Expected compensation - Currency"),
    Field(
        "expected_salary",
        "Expected Compensation - Amount",
        "Use the full amount in the specified currency.",
    ),
    Field(
        "current_pay_type",
        "Current / Last compensation Type",
        "Uses the same pay period as expected compensation.",
    ),
    Field(
        "current_pay_currency",
        "Current / Last compensation - Currency",
        "Uses the same currency as expected compensation.",
    ),
    Field(
        "current_salary",
        "Current / Last compensation - Amount",
        "Use the full amount in the specified currency.",
    ),
]
JOB = [
    review(
        "relevant_years",
        "Relevant experience (in years)",
        "Only count experience relevant to this particular role.",
    ),
    review("relevant_months", "Relevant experience in Months (0 to 11)"),
    Field("current_company", "Current/Last Employer", "Use the payroll employer for both positions."),
    Field("designation", "Current / Last Designation"),
    Field("preferred_location", "Preferred Location", "Independent of the city filter."),
]
AVAILABILITY = [
    Field("notice_days", "Notice Period (Days)", "Contractual notice. Edit Notice period in Settings."),
    Field(
        "minimum_join_days",
        "Minimum Time to Join (Days)",
        "Earliest possible start. Confirm that early release is available.",
    ),
    Field("relocation", "Willingness to relocate"),
    Field("travel", "Willingness to travel"),
]
REASON = review("reason_for_change", "Reason for change", "Up to 100 characters. Adjust for the role.")
IDS = manual(
    "identity",
    "Aadhaar and national ID verification",
    "Enter identification yourself and check the declaration before signing. No ID numbers are saved here.",
)
VISA = manual(
    "passport",
    "Passport, visa and immigration status",
    "Review the current requirements. A blank field does not mean No.",
)
DECLARATIONS = manual(
    "declarations",
    "Declarations and consent",
    "Read the employer’s terms and make each declaration yourself.",
)
HISTORY = manual(
    "employment_history",
    "Employment history",
    "Use the confirmed work history in Profile. Keep promotions under one employer.",
)
LAYOUTS = {
    "general": [
        (
            "Contact and links",
            [
                RESUME,
                *CONTACT,
                review("prefix", "Prefix"),
                Field("first_name", "First name"),
                Field("last_name", "Last name"),
                *LINKS,
            ],
        ),
        ("Current and permanent address", [*ADDRESS, *PERMANENT]),
        ("Employment and experience", [*EXPERIENCE, *JOB, *SKILLS, REASON, HISTORY]),
        (
            "Salary and availability",
            [
                *PAY,
                Field("notice_period", "Notice period"),
                *AVAILABILITY,
                Field("Mode of work", "Mode of work"),
            ],
        ),
        ("Education", [QUALIFICATION, *EDUCATION]),
        (
            "Eligibility and personal details",
            [
                Field("work_authorization", "Work authorization country"),
                AUTHORIZATION,
                DATE_OF_BIRTH,
                NATIONALITY,
                *CIVIL_STATUS,
                GENDER,
                IDS,
                VISA,
                DECLARATIONS,
            ],
        ),
    ],
    "turgon": [
        ("Submit your application", [RESUME, *CONTACT, EMPLOYER]),
        ("Links", LINKS),
    ],
    "birlasoft": [
        ("1 · Getting started", [RESUME]),
        (
            "2 · Profile information",
            [
                review("prefix", "Prefix"),
                Field("first_name", "First Name"),
                Field("last_name", "Last Name"),
                *ADDRESS,
                GENDER,
                Field("phone_local", "Cell Number", "Local number for the selected country."),
                Field("email", "Email"),
                *EXPERIENCE,
                AUTHORIZATION,
                *SKILLS,
                Field(
                    "expected_salary",
                    "Expected Salary/Cost (Global)",
                    "Keep the same amount as expected annual pay.",
                ),
            ],
        ),
        (
            "3–4 · Work experience",
            [
                HISTORY,
                manual(
                    "internal_history",
                    "Work Experience Within Company",
                    "Only include previous work at Birlasoft.",
                ),
            ],
        ),
        (
            "5 · Job-specific information",
            [
                Field("current_location", "Current Location", "City only."),
                *PERMANENT,
                QUALIFICATION,
                DATE_OF_BIRTH,
                NATIONALITY,
                IDS,
                *CIVIL_STATUS,
            ],
        ),
        ("5 · Compensation", PAY),
        (
            "5 · Employment and availability",
            [
                *JOB,
                *AVAILABILITY,
                manual(
                    "referral",
                    "Enter Employee No (If Referral Employee)",
                    "Only enter a verified referral.",
                ),
                REASON,
                manual(
                    "interview",
                    "Interviewed in Birlasoft in last 6 months",
                    "Check the last six months on the date you apply.",
                ),
                VISA,
                Field(
                    "employer_1",
                    "Employer Name (1)",
                    "Use one entry for one employer, even after a promotion.",
                ),
            ],
        ),
        (
            "5 · Education",
            [
                manual(
                    "postgraduate",
                    "Post Graduate Degree",
                    "Leave blank if you have no postgraduate qualification.",
                ),
                *EDUCATION,
            ],
        ),
        (
            "5 · Declarations",
            [
                manual(
                    "relatives",
                    "Relatives working at Birlasoft",
                    "Answer for this employer. Complete dependent fields only as the form directs.",
                ),
                manual(
                    "conflicts",
                    "Financial interests and other business activities",
                    "Check for conflicts involving you or your relatives before answering.",
                ),
                DECLARATIONS,
            ],
        ),
        (
            "6 · Additional information",
            [
                manual(
                    "cover_letter",
                    "Cover letter and additional documents",
                    "Only attach documents intended for this opening.",
                ),
            ],
        ),
        (
            "7 · Review",
            [
                manual(
                    "review",
                    "Final review",
                    "Check documents, answers and application history before submitting.",
                ),
            ],
        ),
    ],
}

MANUAL_KEYS = {f.key for layout in LAYOUTS.values() for _, fields in layout for f in fields if f.manual}


def form_for(company):
    name = " ".join(company.casefold().split())
    if name in {"birlasoft", "birlasoft limited", "birlasoft ltd", "birlasoft ltd."}:
        return "birlasoft"
    return "turgon" if name == "turgon ai" else "general"


def _saved(conn, profile):
    saved = json.loads(db.state(conn, STORE, "{}"))
    if not profile or not saved:
        return {}
    if saved["profile_id"] != profile["id"]:
        old = conn.execute("SELECT data FROM profiles WHERE id=?", (saved["profile_id"],)).fetchone()
        email = profile["data"].get("email", "").strip().casefold()
        if not old or not email or json.loads(old[0]).get("email", "").strip().casefold() != email:
            return {}
    return saved


def revision(conn, profile):
    return f"{profile['id'] if profile else 0}-{_saved(conn, profile).get('revision', '')}"


def validate(key, raw):
    value = raw.strip()
    if not value:
        return ""
    if key not in EDITABLE or len(value) > 250 or any(ord(c) < 32 for c in value):
        raise ValueError("Use a single line of up to 250 characters for each answer.")
    if key == "reason_for_change" and len(value) > 100:
        raise ValueError("Keep the reason for change within 100 characters.")
    if key in {"minimum_join_days", "relevant_months", "relevant_years"}:
        limit = {"minimum_join_days": 3650, "relevant_years": 100, "relevant_months": 11}[key]
        if not re.fullmatch(r"[0-9]{1,4}", value) or int(value) > limit:
            raise ValueError(f"Use a whole number from 0 to {limit} for {key.replace('_', ' ')}.")
    if key in {"github_url", "linkedin_url"}:
        link = urlsplit(value)
        host = "github.com" if key == "github_url" else "linkedin.com"
        path = r"/[\w-]+/?" if key == "github_url" else r"/in/[\w%.-]+/?"
        if (
            link.scheme != "https"
            or link.netloc.lower() not in {host, "www." + host}
            or not re.fullmatch(path, link.path)
            or link.query
            or link.fragment
        ):
            raise ValueError(f"Use a direct HTTPS profile link on {host} without tracking parameters.")
    return value


def save(conn, profile, changes, expected_revision):
    """Call in a writer transaction so stale form posts cannot overwrite other edits."""
    if not profile or db.state(conn, "profile") != str(profile["id"]):
        raise ValueError("Confirm a résumé profile before saving new answers.")
    if expected_revision != revision(conn, profile):
        raise ValueError("These details changed. Refresh the guide and try again.")
    if changes.keys() - EDITABLE:
        raise ValueError("This field cannot be saved here.")
    values = _saved(conn, profile).get("values", {}).copy()
    for key, raw in changes.items():
        value = validate(key, raw)
        if value:
            values[key] = value
        else:
            values.pop(key, None)
    record = {"profile_id": profile["id"], "revision": secrets.token_hex(12), "values": values}
    db.put(conn, STORE, json.dumps(record))
    db.event(conn, "settings", "Application guide updated")


def _values(profile, saved, answers):
    data = profile["data"] if profile else {}
    values = {key: saved.get(key, "") for key in EDITABLE}
    for key in ("name", "email", "phone", "location"):
        values[key] = data.get(key) or ""
    if values["phone"].startswith("+"):
        values["phone"] = "+" + re.sub(r"\D", "", values["phone"])
    values["phone_local"] = values["phone"]
    if values["country"].casefold() == "india" and re.fullmatch(r"\+91[0-9]{10}", values["phone"]):
        values["phone_local"] = values["phone"][3:]
    values["current_city"] = values["current_location"] = values["location"].split(",")[0].strip()
    if data.get("years") is not None:
        total = round(float(data["years"]) * 12)
        values["total_years"], values["additional_months"] = map(str, divmod(total, 12))
    notice = re.fullmatch(r"([0-9]+)\s*(?:days?)?", answers.get("notice_period", ""), re.IGNORECASE)
    values["notice_days"] = notice[1] if notice else ""
    values["employer_1"] = values["current_company"]
    values["current_pay_type"] = values["compensation_type"]
    values["current_pay_currency"] = values["compensation_currency"]
    return answers | values


def prepared_answers(conn, profile):
    """Preserve existing answers and expose only supported fields to approved mappings."""
    answers = db.answers(conn)
    guide = _saved(conn, profile)
    if not guide:
        return answers
    values = _values(profile, guide["values"], answers)
    derived = {
        "current_city",
        "current_location",
        "phone_local",
        "notice_days",
        "total_years",
        "additional_months",
        "current_pay_type",
        "current_pay_currency",
        "employer_1",
    }
    # Additional questions must not override the guide or re-enable its review-only keys.
    extra = {k: v for k, v in answers.items() if k not in EDITABLE | MANUAL_KEYS | derived}
    return extra | {k: values[k] for k in sorted(REUSABLE | derived) if values.get(k)}


def groups(conn, profile, form):
    values = _values(profile, _saved(conn, profile).get("values", {}), db.answers(conn))
    result = []
    for title, specs in LAYOUTS[form]:
        rows = []
        for f in specs:
            rows.append(
                {
                    "key": f.key,
                    "label": f.label,
                    "value": "" if f.manual else values.get(f.key, ""),
                    "hint": f.hint,
                    "review": f.review,
                    "manual": f.manual,
                    "editable": bool(profile) and f.key in EDITABLE,
                }
            )
        result.append({"title": title, "rows": rows})
    return result
