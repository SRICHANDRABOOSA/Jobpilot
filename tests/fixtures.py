"""Fictional inputs for isolated tests. The application never imports this module."""

TEXT = """Aria Patel
aria@example.com | +1 202 555 0146 | Bengaluru, India
https://www.linkedin.com/in/example-aria
Backend Engineer with 5 years of experience building web applications.

Skills
Python, SQL, FastAPI, PostgreSQL, Docker, AWS, Git, JavaScript, React

Experience
Backend Engineer | Maple Systems | 2021 - 2026
Built data services with Python, FastAPI and PostgreSQL.
Managed container deployments with Docker and AWS.
Developed dashboards with JavaScript, React and SQL.

Education
B.Tech in Computer Science, Example Institute, 2021
"""


def posting(*, source="greenhouse", missing_skill=False):
    company, title, skill, number = (
        ("Tundra", "Rust Developer", "Rust", "1001")
        if missing_skill
        else ("Trellis", "Python Developer", "Python", "1000")
    )
    return {
        "company": company,
        "title": title,
        "location": "Bengaluru",
        "description": f"Required skills: {skill}, SQL. Minimum 2 years of experience.",
        "source": source,
        "url": f"https://jobs.example.com/{company.lower()}/{number}",
        "external_id": number,
        "min_years": 2,
        "required_skills": [skill, "SQL"],
    }
