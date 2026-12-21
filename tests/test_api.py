import unittest
from fraud_api import FraudAPI, ApiError

class Response:
    status=200
    async def __aenter__(self): return self
    async def __aexit__(self,*args): pass
    async def json(self): return {"letters":[{"uid":"test","subject":"Hello"}]}

class Session:
    def __init__(self): self.calls=[]
    def get(self,url,**kwargs):
        self.calls.append((url,kwargs))
        return Response()

class TestAPI(unittest.IsolatedAsyncioTestCase):
    async def test_reject_unlisted(self):
        session=Session()
        api=FraudAPI(session,"test-not-secret",["mine@example.com"])
        with self.assertRaises(ApiError): await api.letters("other@example.com")
        with self.assertRaises(ApiError): await api.letter("other@example.com","test")
        self.assertEqual(session.calls,[])
    async def test_request(self):
        session=Session()
        api=FraudAPI(session,"test-not-secret",["mine@example.com"])
        self.assertEqual((await api.letters("mine@example.com"))[0]["uid"],"test")
        url,args=session.calls[0]
        self.assertEqual(url,"https://fraud.cat/api/pub/v1/mail/letters")
        self.assertEqual(args["params"],{"address":"mine","domain":"example.com"})
        self.assertFalse(args["allow_redirects"])
