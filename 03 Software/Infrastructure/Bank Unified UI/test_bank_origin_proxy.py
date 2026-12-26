"""Same-origin Bank proxy tests, without external network/production data."""
from email.message import Message
from flask import Flask, request
import bank_origin_proxy as proxy

ORIGIN="https://g42u5bw5i8.us-east-1.awsapprunner.com"
BANK_COOKIE="rfone_production_bank"


def headers(**values):
    x=Message()
    for key,val in values.items():
        x[key.replace("_","-")]=val
    return x


def run():
    for invalid in (
        "http://g42u5bw5i8.us-east-1.awsapprunner.com",
        "https://evil.example.com",
        "https://g42u5bw5i8.us-east-1.awsapprunner.com.evil.com",
        "https://user:pass@g42u5bw5i8.us-east-1.awsapprunner.com",
    ):
        try:
            proxy._base_url(invalid)
            raise AssertionError("Untrusted destination accepted "+invalid)
        except ValueError:
            pass
    for invalid in ("/private", "/bank/%2e%2e/secret", "/bank//private",
                    "/bank/_assets/../../private"):
        try:
            proxy._safe_path(invalid)
            raise AssertionError("Unsafe path accepted "+invalid)
        except ValueError:
            pass
    assert proxy._safe_path("/bank/_assets/static/js/bank-movements.js") == "/static/js/bank-movements.js"
    assert proxy._rewrite_assets(
        '<link href="/static/css/rf-one.css"><img src="/shared-brand/logo.png">'
    ) == '<link href="/bank/_assets/static/css/rf-one.css"><img src="/bank/_assets/shared-brand/logo.png">'
    assert proxy._map_location(ORIGIN + "/bank/movimenti", ORIGIN) == "/bank/movimenti"

    app=Flask("bank-origin-proxy-test")
    events=[]
    real=proxy.upstream_request
    try:
        def mocked(origin,path,**kwargs):
            events.append((path, kwargs))
            if path=="/sso/launch":
                assert kwargs["method"]=="POST"
                assert b"ticket=SIGNED" in kwargs["body"]
                return proxy.UpstreamResult(
                    303,b"",headers(Location="/bank/movimenti",
                        Set_Cookie=BANK_COOKIE+"=signed-bank-session; Path=/; Secure; HttpOnly"))
            if path=="/bank/movimenti":
                assert kwargs["cookie"]==BANK_COOKIE+"=signed-bank-session"
                assert "rfone_session" not in kwargs["cookie"]
                return proxy.UpstreamResult(
                    200,b'<html><link href="/static/css/rf-one.css">'
                        b'<a href="https://rfone.romesflavours.com/">RF-One</a>'
                        b'</html>',headers(Content_Type="text/html; charset=utf-8"))
            if path=="/static/css/rf-one.css":
                return proxy.UpstreamResult(200,b"body{background:white}",
                                            headers(Content_Type="text/css"))
            if path=="/bank/movimenti/save":
                assert kwargs["method"]=="POST"
                assert kwargs["body"]==b"why=21"
                assert kwargs["cookie"]==BANK_COOKIE+"=signed-bank-session"
                return proxy.UpstreamResult(200,b'{"saved":1}',
                                            headers(Content_Type="application/json"))
            raise AssertionError("Unexpected proxy path "+path)
        proxy.upstream_request=mocked

        @app.route("/sso-test")
        def sso_test():
            return proxy.launch_bank(ORIGIN,"SIGNED",BANK_COOKIE)
        @app.route("/bank/movimenti",methods=["GET"])
        def movimenti():
            return proxy.forward_bank(ORIGIN,BANK_COOKIE)
        @app.route("/bank/_assets/<path:resource>",methods=["GET"])
        def assets(resource):
            return proxy.forward_bank(ORIGIN,BANK_COOKIE)
        @app.route("/bank/movimenti/save",methods=["POST"])
        def bank_write():
            return proxy.forward_bank(ORIGIN,BANK_COOKIE)

        with app.test_client() as client:
            result=client.get("/sso-test",base_url="https://rfone.romesflavours.com")
            assert result.status_code==303
            assert result.headers["Location"]=="/bank/movimenti"
            assert "Path=/bank" in result.headers.get("Set-Cookie","")
            client.set_cookie("rfone_session","secret-not-to-leak",domain="rfone.romesflavours.com")
            view=client.get("/bank/movimenti",base_url="https://rfone.romesflavours.com")
            assert view.status_code==200
            assert '/bank/_assets/static/css/rf-one.css' in view.get_data(as_text=True)
            assert 'href="https://rfone.romesflavours.com/"' in view.get_data(as_text=True)
            response=client.get("/bank/_assets/static/css/rf-one.css",base_url="https://rfone.romesflavours.com")
            assert response.status_code==200 and response.mimetype=="text/css"
            response=client.post("/bank/movimenti/save",data="why=21",content_type="application/x-www-form-urlencoded",
                                 base_url="https://rfone.romesflavours.com")
            assert response.status_code==200
            assert response.get_json()=={"saved":1}
        assert len(events)==4
        print("BANK_SAME_ORIGIN_PROXY_UNIT_PASS",{
            "sso":303,"bank_page":200,"asset":200,
            "post":200,"source_session_forwarded":False
        })
    finally:
        proxy.upstream_request=real


if __name__=="__main__":
    run()
