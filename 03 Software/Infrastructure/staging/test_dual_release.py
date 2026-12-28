"""Offline guard tests for the RF-One paired release. No AWS calls."""
import unittest
from unittest.mock import patch
import dual_release as mod

def service(name, stage=False, secret="arn:aws:secretsmanager:us-east-1:418674484214:secret:prod-db"):
    env = {"RFONE_STAGING_WORLD_MODE": "1", "RFONE_MYRF_RELEASE_MODE": "uat",
           "RFONE_STAGING_MODE": "management",
           "RFONE_STAGING_DB_HOST": "rfone-staging-quarantine.internal"} if stage else {}
    return {
        "ServiceName": name, "Status": "RUNNING",
        "SourceConfiguration": {"ImageRepository": {"ImageConfiguration": {
            "RuntimeEnvironmentVariables": env,
            "RuntimeEnvironmentSecrets": {"RFONE_DATABASE_URL": secret}}}},
        "NetworkConfiguration": {"EgressConfiguration": {"EgressType": "VPC"}}}

class DualReleaseGuards(unittest.TestCase):
    def setUp(self):
        self.prod = service("rfone-web")
        self.stage = service("rfone-staging-world", True,
            "arn:aws:secretsmanager:us-east-1:418674484214:secret:stage-db")

    def test_distinct_database_and_secrets_pass(self):
        mod.verify_isolation(self.prod, self.stage)

    def test_reject_shared_database(self):
        p=self.prod["SourceConfiguration"]["ImageRepository"]["ImageConfiguration"]["RuntimeEnvironmentSecrets"]
        s=self.stage["SourceConfiguration"]["ImageRepository"]["ImageConfiguration"]["RuntimeEnvironmentSecrets"]
        s["RFONE_DATABASE_URL"]=p["RFONE_DATABASE_URL"]
        with self.assertRaises(mod.ReleaseError):
            mod.verify_isolation(self.prod,self.stage)

    def test_reject_provider_token(self):
        s=self.stage["SourceConfiguration"]["ImageRepository"]["ImageConfiguration"]["RuntimeEnvironmentSecrets"]
        s["RFONE_SMTP_PASSWORD"]="arn:aws:secretsmanager:us-east-1:418674484214:secret:stage-mail"
        with self.assertRaises(mod.ReleaseError):
            mod.verify_isolation(self.prod,self.stage)

    def test_reject_missing_staging_mode(self):
        env=self.stage["SourceConfiguration"]["ImageRepository"]["ImageConfiguration"]["RuntimeEnvironmentVariables"]
        env["RFONE_STAGING_WORLD_MODE"]="0"
        with self.assertRaises(mod.ReleaseError):
            mod.verify_isolation(self.prod,self.stage)

    def test_reject_unrestricted_stage_egress(self):
        self.stage["NetworkConfiguration"]["EgressConfiguration"]["EgressType"]="DEFAULT"
        with self.assertRaises(mod.ReleaseError):
            mod.verify_isolation(self.prod,self.stage)

    def test_exact_operation_id(self):
        state={"n":0}
        def simulate(*args,**kwargs):
            state["n"]+=1
            if state["n"]==1:
                return {"OperationSummaryList":[
                    {"Id":"old","Status":"SUCCEEDED","Type":"UPDATE_SERVICE"},
                    {"Id":"new","Status":"IN_PROGRESS","Type":"UPDATE_SERVICE"}]}
            return {"OperationSummaryList":[
                {"Id":"new","Status":"SUCCEEDED","Type":"UPDATE_SERVICE"}]}
        with patch.object(mod,"aws",side_effect=simulate), patch.object(mod.time,"sleep"):
            mod.poll_success("service","new",profile="offline",timeout_seconds=3)
        self.assertEqual(state["n"],2)

    def test_rollback_is_failure(self):
        response={"OperationSummaryList":[
            {"Id":"new","Status":"ROLLBACK_SUCCEEDED","Type":"UPDATE_SERVICE"}]}
        with patch.object(mod,"aws",return_value=response):
            with self.assertRaises(mod.ReleaseError):
                mod.poll_success("service","new",profile="offline",timeout_seconds=3)

if __name__ == "__main__":
    unittest.main()
