"""v26 CORE education/certification separation; v25 protocol unchanged."""

from __future__ import annotations

from app.ai.prompts import profile_extract_v25 as v25

PROMPT_VERSION = "profile-extract-v26"

_EDU_CERT_AUTHORITY = """Education vs certification (e[] / c[]):
- e[] = explicit academic history (학교/재학/학위/졸업). sc is a school,
  NEVER a qualification, license, vendor certificate, or issuer.
- c[] = actual credentials held by the person. 자격/자격증/자격면허/
  qualifications/certifications sections belong in c[], not e[].
  Include all supported credentials even if acquisition date or issuer is absent.
- Example: "자격: 정보처리기사, ITIL" => two c[] items only.
  No academic evidence => omit e[]. A header/image label alone is not a row.
- Do not output the same credential in both e[] and c[]. Keep separate
  academic and credential rows only with independent source evidence.
- Project tool mentions, exam preparation and course names alone are not
  proof of certification. Do not invent missing schools, credentials or dates.
- Prefer same-row/section verbatim r.q for e[] and c[] with correct d/p;
  never borrow a project or adjacent row quote. If unavailable, omit r, not
  fabricate it. Keep distinct supported records; merge only proven duplicates.
""".strip()

CORE_SYSTEM_PROMPT = (
    v25.CORE_SYSTEM_PROMPT
    .replace(
        "- ALL employer w[] (authority below). ALL real education; certs with acq/issuer.",
        "- ALL employer w[] (authority below). ALL evidenced education and credentials.",
        1,
    )
    .replace(
        "Certification: 취득/발급일=>acq; keep issuer; never invent exp.",
        _EDU_CERT_AUTHORITY + "\n\n"
        "Certification: 취득/발급일=>acq; keep issuer when explicit; never invent exp.",
        1,
    )
    .replace(
        "Budget: complete compact CORE; no projects; omit optional r to save tokens.",
        "Budget: complete compact CORE; no projects; prefer real e/c refs; "
        "omit other optional r to save tokens.",
        1,
    )
)
