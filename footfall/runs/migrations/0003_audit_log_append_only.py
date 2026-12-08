"""Make the audit log append-only: no update, and no delete of an entry under a year old.

The comparison in the delete trigger is on text. Django keeps an SQLite datetime as
`YYYY-MM-DD HH:MM:SS[.ffffff]` in UTC, which sorts as the time does.

A later migration that rebuilds `runs_auditevent` drops these triggers; `tests/test_audit.py` fails then.

The delete trigger does not fire when `INSERT OR REPLACE` deletes a row, while SQLite's recursive
triggers are off, as they are by default. Footfall never issues one.
"""

from django.db import migrations

CREATE = """
CREATE TRIGGER runs_auditevent_append_only BEFORE UPDATE ON runs_auditevent
BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;
CREATE TRIGGER runs_auditevent_kept_a_year BEFORE DELETE ON runs_auditevent
WHEN OLD.at > datetime('now', '-365 days')
BEGIN SELECT RAISE(ABORT, 'the audit log keeps each entry for a year'); END;
"""

DROP = """
DROP TRIGGER runs_auditevent_append_only;
DROP TRIGGER runs_auditevent_kept_a_year;
"""


class Migration(migrations.Migration):
    dependencies = [("runs", "0002_auditevent_person_instance_readable")]

    operations = [migrations.RunSQL(CREATE, reverse_sql=DROP)]
