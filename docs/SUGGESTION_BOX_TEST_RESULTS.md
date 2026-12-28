# Suggestion Box — Backend Test Results

**Branch:** `feat/arrakis-suggestions` (branched from `main`)  
**Migration:** `migrations/021_suggestions.sql`  
**Routes:** `app/api/suggestions_routes.py`

## Automated Test Run

```bash
python -m pytest tests/test_suggestions.py tests/test_tickets.py tests/test_kudos.py -v
```

**Result:** `9 passed` in `3.92s` (mocked DB pool via `get_db_pool`).

| Suite | Test Case | Status |
| :--- | :--- | :--- |
| `tests/test_suggestions.py` | `test_create_anonymous_suggestion_masks_author` | PASSED |
| `tests/test_suggestions.py` | `test_status_update_requires_hr_or_admin` | PASSED |
| `tests/test_suggestions.py` | `test_employee_list_filters_to_own_suggestions_only` | PASSED |
| `tests/test_tickets.py` | `test_full_ticket_lifecycle_and_notifications` | PASSED |
| `tests/test_tickets.py` | `test_rbac_idor_and_internal_note_protection` | PASSED |
| `tests/test_tickets.py` | `test_anonymous_complaint_masking` | PASSED |
| `tests/test_tickets.py` | `test_self_resolution_guardrail_and_reopen_and_summary` | PASSED |
| `tests/test_tickets.py` | `test_attachment_upload_and_validation` | PASSED |
| `tests/test_kudos.py` | `test_kudos_lifecycle_and_permissions` | PASSED |

## Verified Behavior
- Anonymous suggestions mask `author_name` as `"Anonymous"` while preserving `is_mine` for the submitter.
- Non-HR/non-Admin users only receive their own submissions (`s.author_id = $1::uuid`) and cannot view or upvote other employees' suggestions (`403`).
- Only HR and Admin can update suggestion status (`PATCH /suggestions/{id}/status`).
