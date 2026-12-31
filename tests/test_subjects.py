import sqlite3

from bot import db, subjects


def test_names_spelling_and_digits():
    assert subjects.subject_of(["فصل ۵ رياضي ۲.pdf"], []) == ("ریاضی", "ریاضی عمومی ۲")
    assert subjects.subject_of(["جزوه_زیست_شناسی_عمومی.pdf"], []) == ("زیستی و پزشکی", "زیست‌شناسی")
    assert subjects.subject_of(["6.pdf"], [""]) is None


def test_text_opening_wins():
    text = "مبانی کامپیوتر و برنامه سازی ... کامپایلر چیست"
    assert subjects.subject_of(["c 2.pdf"], [text])[1] == "مبانی برنامه‌نویسی"


def test_tags():
    assert subjects.tags("ریاضی", "ریاضی عمومی ۱") == "#ریاضی #ریاضی_عمومی_۱"
    assert subjects.tags("شیمی", "شیمی") == "#شیمی"
    assert subjects.tags("زیستی و پزشکی", "زیست‌شناسی") == "#زیستی_و_پزشکی #زیست_شناسی"


def test_subject_shared_by_course_code(tmp_path):
    path = str(tmp_path / "u.db")
    db.init(path)
    db.put_class("a", "h", "a", "", "2792", ["ف5-نیرو.pdf"])
    db.put_class("b", "h", "b", "", "2792")
    assert db.class_subject("b") is None
    db.set_subject("a", "فیزیک", "فیزیک عمومی")
    db.set_subject("a", "x", "y")
    assert db.class_subject("a") == db.class_subject("b") == ("فیزیک", "فیزیک عمومی")
    db.init(path)
    db.put_class("a", "h", "a", "T")
    assert db.class_files("a") == ("T", ["ف5-نیرو.pdf"])
    assert sqlite3.connect(path).execute("SELECT subject FROM classes WHERE key='a'").fetchone()
