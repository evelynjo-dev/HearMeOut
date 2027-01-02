import csv
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path
from werkzeug.security import check_password_hash
from app import create_app

class HearMeOutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.app = create_app({"TESTING": True, "DATABASE": str(self.root / "test.db"),
                               "UPLOAD_FOLDER": str(self.root / "uploads"), "SECRET_KEY":"test-only-secret"})
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def signup(self, client=None, mail="demo@ksrce.ac.in"):
        client = client or self.client
        return client.post("/api/signup", json={"mail":mail,"name":"Fictional Student","category":"student","password":"DemoPassword123"})

    def login(self, client=None, mail="demo@ksrce.ac.in", password="DemoPassword123"):
        client = client or self.client
        return client.post("/api/login", json={"mail":mail, "category":"student","password":password})

    def test_auth(self):
        self.assertEqual(self.signup().status_code, 201)
        self.assertEqual(self.signup().status_code, 409)
        con = sqlite3.connect(self.root / "test.db")
        password_hash = con.execute("SELECT password_hash FROM users").fetchone()[0]
        con.close()
        self.assertNotEqual(password_hash, "DemoPassword123")
        self.assertTrue(check_password_hash(password_hash, "DemoPassword123"))
        self.assertEqual(self.login(password="wrong").status_code, 401)
        self.assertEqual(self.login().status_code, 200)
        self.assertEqual(self.client.get("/api/workspace").status_code, 200)
        self.client.post("/api/logout")
        self.assertEqual(self.client.get("/api/workspace").status_code, 401)

    def test_complaints(self):
        self.signup(); self.login()
        form = {"type":"common","category":"Bus","reporting_mode":"anonymous","title":"Fictional bus issue",
                "description":"Test complaint","dept":"CSE","year":"2","priority":"Low",
                "name":"MUST NOT SAVE","reg_no":"MUST NOT SAVE",
                "proof":(io.BytesIO(b"test evidence"), "private_name.txt")}
        response = self.client.post("/api/complaints", data=form, content_type="multipart/form-data")
        self.assertEqual(response.status_code, 201, response.get_json())
        ref = response.get_json()["ref_no"]
        with sqlite3.connect(self.root / "test.db") as conn:
            name, reg, owner, path = conn.execute("SELECT name,reg_no,owner_id,proof_path FROM complaints WHERE ref_no=?", (ref,)).fetchone()
        self.assertIsNone(name); self.assertIsNone(reg); self.assertIsNone(owner)
        self.assertNotIn("private_name", path)
        self.assertEqual((self.root / "uploads" / path).read_bytes(), b"test evidence")
        self.assertEqual(self.client.get("/uploads/"+path).status_code, 404)
        tracked = self.client.get("/api/complaints/"+ref)
        self.assertEqual(tracked.status_code, 200)
        self.assertEqual(tracked.get_json()["status"], "Submitted")
        self.assertEqual(self.client.get("/api/complaints/GRV-BAD").status_code, 404)
        # Identified complaint is private to the authenticated user.
        response = self.client.post("/api/complaints", data={
            "type":"department","category":"Lab","reporting_mode":"identified","title":"Lab sample",
            "description":"Fictional lab complaint","reg_no":"TEST-1","priority":"Medium"
        })
        self.assertEqual(response.status_code, 201, response.get_json())
        identified = response.get_json()["ref_no"]
        another = self.app.test_client()
        self.signup(another, "second@ksrce.ac.in"); self.login(another, "second@ksrce.ac.in")
        self.assertEqual(another.get("/api/complaints/"+identified).status_code, 404)
        self.assertEqual(another.get("/api/workspace").get_json()["records"], [])
        action = self.client.post("/api/tickets/action", json={"id":identified,"action":"advance","queue":"Department coordinator","note":"Demo review"})
        self.assertEqual(action.status_code, 200, action.get_json())
        self.assertEqual(self.client.get("/api/complaints/"+identified).get_json()["status"], "Under Review")

    def test_sensitive_exception_and_validation(self):
        self.signup(); self.login()
        form = {"type":"department","category":"Harassment","reporting_mode":"anonymous","title":"Fictional concern",
                "description":"Fictional test","dept":"CSE","year":"1","priority":"Low"}
        result = self.client.post("/api/complaints", data=form)
        self.assertEqual(result.status_code, 201, result.get_json())
        self.assertEqual(result.get_json()["created"]["priority"], "Urgent")
        self.assertEqual(result.get_json()["created"]["route"], "Safeguarding office")
        form["category"] = "Lab"
        self.assertEqual(self.client.post("/api/complaints", data=form).status_code, 400)

    def test_insights_filters_metrics_and_private_export(self):
        self.assertEqual(self.client.get("/api/insights").status_code, 401)
        self.assertEqual(self.client.get("/api/insights/export").status_code, 401)
        self.signup(); self.login()
        empty = self.client.get("/api/insights").get_json()["metrics"]
        self.assertEqual(empty["total"], 0)
        self.assertIsNone(empty["resolution_rate"])
        self.assertIsNone(empty["average_resolution_hours"])

        def report(kind, category, title, priority="Medium"):
            response = self.client.post("/api/complaints", data={
                "type": kind, "category": category, "reporting_mode": "identified",
                "title": title, "description": "PRIVATE TEST DESCRIPTION",
                "reg_no": "SECRET-REGISTER", "priority": priority})
            self.assertEqual(response.status_code, 201)
            return response.get_json()["ref_no"]

        first = report("common", "Bus", "CONFIDENTIAL TITLE")
        old = report("department", "Lab", "OLD REPORT")
        urgent = report("common", "Harassment", "PRIVATE URGENT REPORT")
        withdrawn = report("common", "Food", "WITHDRAWN REPORT")

        for i in range(3):
            self.assertEqual(self.client.post("/api/tickets/action", json={
                "id": first, "action": "advance", "queue": "Transport",
                "note": "Fictional progress"}).status_code, 200)
        self.assertEqual(self.client.post("/api/tickets/action", json={
            "id": first, "action": "feedback", "rating": 4}).status_code, 200)
        self.assertEqual(self.client.post("/api/tickets/action", json={
            "id": withdrawn, "action": "withdraw"}).status_code, 200)
        with sqlite3.connect(self.root / "test.db") as conn:
            conn.execute("UPDATE complaints SET created_at=? WHERE ref_no=?",
                         ("2000-01-01T00:00:00+00:00", old))
            conn.execute("UPDATE complaints SET due_at=? WHERE ref_no=?",
                         ("2000-01-01T00:00:00+00:00", urgent))

        all_reports = self.client.get("/api/insights").get_json()
        m = all_reports["metrics"]
        self.assertEqual((m["total"], m["resolved"], m["open"], m["withdrawn"]), (4, 1, 2, 1))
        self.assertEqual(m["urgent_open"], 1)
        self.assertEqual(m["overdue_awaiting_review"], 1)
        self.assertEqual(m["escalated"], 1)
        self.assertEqual(m["resolution_rate"], 33.3)
        self.assertEqual(m["resolution_time_sample"], 1)
        self.assertGreaterEqual(m["average_resolution_hours"], 0)
        self.assertEqual(m["average_feedback"], 4)
        self.assertEqual(sum(r["count"] for r in all_reports["by_month"]), 4)
        self.assertEqual(sum(r["count"] for r in all_reports["by_status"]), 4)
        recent = self.client.get("/api/insights?days=7&type=common").get_json()
        self.assertEqual(recent["metrics"]["total"], 3)
        self.assertEqual(recent["metrics"]["resolution_rate"], 50)
        self.assertEqual(self.client.get("/api/insights?days=7&type=department").get_json()["metrics"]["total"], 0)
        self.assertEqual(self.client.get("/api/insights?days=invalid").status_code, 400)
        self.assertEqual(self.client.get("/api/insights/export?type=invalid").status_code, 400)

        response = self.client.get("/api/insights/export?days=7&type=common")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "text/csv")
        self.assertIn("attachment", response.headers["Content-Disposition"])
        exported = response.get_data(as_text=True)
        rows = list(csv.reader(io.StringIO(exported)))
        self.assertIn(["metric", "total", "3"], rows)
        for private in (first, old, urgent, withdrawn, "CONFIDENTIAL TITLE",
                        "PRIVATE TEST DESCRIPTION", "SECRET-REGISTER", "demo@ksrce.ac.in"):
            self.assertNotIn(private, exported)
            self.assertNotIn(private, str(recent))
        another = self.app.test_client()
        self.signup(another, "other@ksrce.ac.in"); self.login(another, "other@ksrce.ac.in")
        self.assertEqual(another.get("/api/insights").get_json()["metrics"]["total"], 0)
        self.assertIn(["metric", "total", "0"], list(csv.reader(io.StringIO(
            another.get("/api/insights/export").get_data(as_text=True)))))

    def test_insights_anonymous_reference_scope(self):
        self.signup(); self.login()
        response = self.client.post("/api/complaints", data={
            "type": "department", "category": "Ragging", "reporting_mode": "anonymous",
            "title": "Fictional", "description": "Fictional", "dept": "CSE", "year": "2"})
        self.assertEqual(response.status_code, 201)
        ref = response.get_json()["ref_no"]
        self.assertEqual(self.client.get("/api/insights").get_json()["metrics"]["total"], 1)
        another = self.app.test_client()
        self.signup(another, "other@ksrce.ac.in"); self.login(another, "other@ksrce.ac.in")
        self.assertEqual(another.get("/api/insights").get_json()["metrics"]["total"], 0)
        self.assertEqual(another.get("/api/complaints/"+ref).status_code, 200)
        self.assertEqual(another.get("/api/insights").get_json()["metrics"]["total"], 1)
        another.post("/api/logout")
        self.login(another, "other@ksrce.ac.in")
        self.assertEqual(another.get("/api/insights").get_json()["metrics"]["total"], 0)

    def test_static(self):
        self.assertIn(b"HEAR ME OUT", self.client.get("/").data)
        self.assertEqual(self.client.get("/style.css").status_code, 200)
        response = self.client.get("/campus-story.mp4",headers={"Range":"bytes=0-99"})
        self.assertEqual(response.status_code, 206)
        self.assertEqual(len(response.data), 100)
        response.close()

if __name__ == "__main__":
    unittest.main()
