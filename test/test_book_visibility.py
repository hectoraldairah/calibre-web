import unittest
from types import SimpleNamespace
from unittest.mock import patch

from flask import g
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from werkzeug.exceptions import Forbidden, NotFound

from cps import app, cli_param, constants, db, ub


class BookVisibilityTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        with self.engine.begin() as connection:
            connection.execute(text("ATTACH DATABASE ':memory:' AS calibre"))
        db.Base.metadata.create_all(self.engine)
        ub.Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine)()
        self.session.execute(db.Books.__table__.insert(), [
            {"id": 1, "title": "Public", "uuid": "public"},
            {"id": 2, "title": "Private", "uuid": "private"},
        ])
        self.session.add(ub.HiddenBook(book_id=2))
        self.session.commit()
        self.context = app.test_request_context(method="POST", data={"admin_only": "on"})
        self.context.push()
        g.lib_sql = self.session
        g._login_user = ub.User(
            id=1, role=0, default_language="all", allowed_tags="", denied_tags="")
        self.db = db.CalibreDB()
        self.patches = [
            patch.object(ub, "session", self.session),
            patch.object(db.CalibreDB, "config", SimpleNamespace(config_restricted_column=0)),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.context.pop()
        self.session.close()
        self.engine.dispose()

    def visible_ids(self, **kwargs):
        return [book.id for book in self.session.query(db.Books)
                .filter(self.db.common_filters(**kwargs)).order_by(db.Books.id)]

    def test_non_admin_cannot_list_or_open_hidden_book(self):
        self.assertEqual(self.visible_ids(), [1])
        self.assertIsNone(self.db.get_book(2))
        self.assertIsNone(self.db.get_filtered_book(2, allow_show_archived=True))
        self.assertIsNone(self.db.get_book_by_uuid("private"))
        self.assertIsNone(self.db.get_book_read_archived(2, 0, allow_show_archived=True))
        self.assertEqual(self.db.get_book(1).title, "Public")

    def test_admin_can_list_and_open_hidden_book(self):
        g._login_user.role = constants.ROLE_ADMIN
        self.assertEqual(self.visible_ids(), [1, 2])
        self.assertEqual(self.db.get_book(2).title, "Private")

    def test_anonymous_and_archive_bypass_still_hide_book(self):
        g._login_user.role = constants.ROLE_ANONYMOUS
        self.assertEqual(self.visible_ids(allow_show_archived=True, return_all_languages=True), [1])

    def test_removing_restriction_restores_access(self):
        self.session.query(ub.HiddenBook).delete()
        self.session.commit()
        self.assertEqual(self.visible_ids(), [1, 2])
        self.assertIsNotNone(self.db.get_book(2))

    def visibility_endpoint(self, book_id):
        # Import without opening the installation's Google Drive database.
        with patch.object(cli_param, "gd_path", ":memory:"):
            from cps import web
        with patch.object(web, "_", side_effect=lambda message: message), \
                patch.object(web, "flash"), patch.object(web, "url_for", return_value="/book/1"):
            return web.set_book_visibility.__wrapped__(book_id)

    def test_only_admin_can_change_visibility(self):
        with self.assertRaises(Forbidden):
            self.visibility_endpoint(1)
        self.assertIsNone(self.session.query(ub.HiddenBook).filter_by(book_id=1).first())

    def test_admin_can_hide_idempotently_and_unhide(self):
        g._login_user.role = constants.ROLE_ADMIN
        self.assertEqual(self.visibility_endpoint(1).status_code, 302)
        self.visibility_endpoint(1)
        self.assertEqual(self.session.query(ub.HiddenBook).filter_by(book_id=1).count(), 1)
        with app.test_request_context(method="POST"):
            self.visibility_endpoint(1)
        self.assertEqual(self.session.query(ub.HiddenBook).filter_by(book_id=1).count(), 0)

    def test_missing_book_cannot_be_hidden(self):
        g._login_user.role = constants.ROLE_ADMIN
        with self.assertRaises(NotFound):
            self.visibility_endpoint(999)


if __name__ == "__main__":
    unittest.main()
