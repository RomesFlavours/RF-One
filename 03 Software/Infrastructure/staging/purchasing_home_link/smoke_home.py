"""Live non-mutating Home smoke using existing STAGING login credentials.

Checks the actual authenticated HTML rendered by App Runner, not only a
template in a Docker image. Does not touch production or any database.
"""
import json, re
import boto3
import requests

BASE="https://ztfr9wqfvq.us-east-1.awsapprunner.com"
s=requests.Session()
secret=boto3.client("secretsmanager",region_name="us-east-1").get_secret_value(SecretId="rfone/staging/uat-login")
c=json.loads(secret["SecretString"])
initial=s.get(BASE+"/login",timeout=15)
print("STAGING_LOGIN_PAGE",initial.status_code,flush=True)
token=re.search(r'name="csrf_token" value="([^"]+)"',initial.text)
if not token:raise RuntimeError("Staging MyRF login has no CSRF token.")
r=s.post(BASE+"/login",data={"username":c["username"],"password":c["password"],"csrf_token":token.group(1)},allow_redirects=False,timeout=18)
print("STAGING_LOGIN_POST",r.status_code,"LOCATION",r.headers.get("Location"),flush=True)
if r.status_code not in (302,303):
    print("STAGING_ACCOUNT_LOGIN_NOT_ACCEPTED: screenshot/other login may be required.")
else:
    home=s.get(BASE+"/",timeout=65)
    print("STAGING_HOME_STATUS",home.status_code,flush=True)
    from urllib.parse import urlparse
    print("STAGING_HOME_FINAL_PATH",urlparse(home.url).path,flush=True)
    print("STAGING_HOME_TITLE",re.findall(r"<title[^>]*>(.*?)</title>",home.text,re.I|re.S)[:2],flush=True)
    print("STAGING_HOME_HEADINGS",re.findall(r"<h[12][^>]*>(.*?)</h[12]>",home.text,re.I|re.S)[:6],flush=True)
    print("STAGING_HOME_IS_LOGIN",('name="password"' in home.text),flush=True)
    print("STAGING_HOME_HAS_ACQUISTI","Acquisti / Purchasing" in home.text,flush=True)
    print("STAGING_HOME_HAS_STANDALONE_URL","https://mcyz6c2vdh.us-east-1.awsapprunner.com/" in home.text,flush=True)
    if home.status_code!=200 or "Acquisti / Purchasing" not in home.text:
        raise RuntimeError("Authenticated staging Home does not show Purchasing link.")
