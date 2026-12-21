import tempfile
import unittest
from pathlib import Path
from core import Store, mailbox, domains, letters, body, SchemaError, parse_users

class TestCore(unittest.TestCase):
    def test_mailbox(self):
        self.assertEqual(mailbox("Me@EXAMPLE.COM"),"Me@example.com")
        with self.assertRaises(ValueError): mailbox("x@bad")
    def test_domains(self):
        self.assertEqual(domains({"data":{"domains":[{"domain":"example.com"},"abc.org"]}}),{"example.com","abc.org"})
    def test_letters(self):
        result=letters({"letters":[{"uid":"1","subject":"hello"},{"uid":"1","subject":"hello"}]})
        self.assertEqual(len(result),1)
        with self.assertRaises(SchemaError): letters({"letters":[{"id":"1"}]})
    def test_body(self):
        self.assertEqual(body({"data":{"html":"<p>Hello</p><script>bad</script>"}}),"Hello")
    def test_users(self):
        self.assertEqual(parse_users("11, 22,33"), (11,22,33))
        for bad in ("","0","1,1","1,2,3,4","-1","abc"):
            with self.assertRaises(ValueError): parse_users(bad)
    def test_delivery_per_recipient(self):
        with tempfile.TemporaryDirectory() as d:
            path=str(Path(d)/"test.db")
            s=Store(path)
            s.add("me@example.com")
            box=s.boxes()[0]["id"]
            mid,_,_=s.record(box,[{"uid":"new"}])[0]
            self.assertEqual(s.pending_users(mid,(11,22,33)),[11,22,33])
            s.delivered_to(mid,11)
            s.delivered_to(mid,11)
            s=Store(path)
            self.assertEqual(s.pending_users(mid,(11,22,33)),[22,33])
            s.delivered_to(mid,22)
            s.delivered_to(mid,33)
            self.assertEqual(s.pending_users(mid,(11,22,33)),[])
            s.delivered(mid)
            self.assertEqual(s.pending_users(mid,(11,22,33)),[])
            s.remove(box)
            self.assertEqual(s.pending_users(mid,(11,22,33)),[])
    def test_store(self):
        with tempfile.TemporaryDirectory() as d:
            path=str(Path(d)/"test.db")
            s=Store(path)
            s.add("me@example.com")
            i=s.boxes()[0]["id"]
            old={"uid":"1"}
            self.assertTrue(s.record(i,[old],baseline=True)[0][1])
            new={"uid":"2"}
            mid,seen,_=s.record(i,[new])[0]
            self.assertFalse(seen)
            s.delivered(mid)
            s=Store(path)
            self.assertTrue(s.record(i,[new])[0][1])
            s.remove(i)
            self.assertIsNone(s.message(mid))

if __name__=="__main__": unittest.main()
