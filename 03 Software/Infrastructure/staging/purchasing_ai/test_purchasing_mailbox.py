"""Mailbox source is optional and cannot invent invoice provenance."""
import os
import unittest
from email.message import EmailMessage
from unittest.mock import patch
from purchasing_mailbox_poll import extract_attachments,poll,_digest_fileparts


class MailSourceTest(unittest.TestCase):
    def test_no_staging_mailbox_secret_no_network(self):
        with patch.dict(os.environ,{"PURCHASING_STAGE_BUCKET":"rfone-staging-test"},
                        clear=True):
            self.assertEqual(poll(),{"status":"NOT_CONFIGURED","ingested":0})
    def test_eml_attachment_preserves_only_supported_document(self):
        msg=EmailMessage()
        msg["From"]="vendor@example.com"
        msg["To"]="invoices@romesflavours.com"
        msg["Subject"]="Invoice"
        msg.set_content("Your invoice attached.")
        msg.add_attachment(b"%PDF-1.4 test invoice",maintype="application",
                           subtype="pdf",filename="Invoice 7143.pdf")
        msg.add_attachment(b"random",maintype="application",subtype="octet-stream",
                           filename="send.exe")
        attachments,email=extract_attachments(msg.as_bytes())
        self.assertEqual(len(attachments),1)
        self.assertEqual(attachments[0][0],"Invoice 7143.pdf")
        self.assertEqual(len(_digest_fileparts(attachments)),64)


if __name__=="__main__":
    unittest.main()
