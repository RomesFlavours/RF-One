"""Parser-only PDF import checks; no AWS, user data or production database required."""
import io
import unittest
from reportlab.pdfgen.canvas import Canvas
from training_pdf_import import parse_pdf


def fixture():
    output = io.BytesIO()
    pdf = Canvas(output, pagesize=(612, 792))
    pdf.drawString(50,740,'ROME\u2019S FLAVOURS / MOUNT DORA')
    pdf.drawString(50,710,'SERVER REFERENCE GUIDE')
    pdf.drawString(50,680,'Purpose')
    pdf.drawString(50,660,'Training course for servers to communicate with guests.')
    pdf.drawString(50,630,'Important: This is an unapproved training draft.')
    pdf.showPage()
    for num in range(1,16):
        pdf.drawString(50,740,'ROME\u2019S FLAVOURS / MOUNT DORA')
        pdf.drawString(50,720,'SERVER REFERENCE GUIDE')
        pdf.drawString(50,690,f'{num}. Unit title {num}')
        pdf.drawString(50,665,f'Q: Section {num} example question?')
        pdf.drawString(50,645,f'A: Section {num} explanation for editing.')
        if num==15:
            pdf.drawString(50,600,'BEFORE OFFICIAL RELEASE')
            pdf.drawString(50,580,'Validate ingredients and allergens.')
        pdf.showPage()
    pdf.save()
    return output.getvalue()


class ImportTest(unittest.TestCase):
    def test_reference_pdf_becomes_fifteen_editable_sections(self):
        doc=parse_pdf(fixture(),'RFMD_Server_Guide.pdf')
        self.assertEqual(doc['title'],'Server Reference Guide — Mount Dora')
        self.assertEqual(len(doc['lessons']),15)
        self.assertTrue(all(x['kind']=='text' and 'explanation for editing' in x['text'] for x in doc['lessons']))
        self.assertIn('BEFORE OFFICIAL RELEASE',doc['lessons'][-1]['text'])
        self.assertIn('unapproved training draft',doc['objective'])

    def test_reject_malformed_pdf(self):
        with self.assertRaises(ValueError):
            parse_pdf(b'<html>bad</html>','wrong.pdf')
        with self.assertRaises(ValueError):
            parse_pdf(b'%PDF-invalid','wrong.pdf')


if __name__=='__main__':
    unittest.main()
