"""Excel import acceptance using fresh local databases and synthetic files only."""
import io
import unittest
from zipfile import ZipFile, ZIP_DEFLATED

import attachments
import course_import
from fastapi.testclient import TestClient
import test_round3 as round3


def rewrite(data, member, transform):
    result=io.BytesIO()
    with ZipFile(io.BytesIO(data)) as source, ZipFile(result,'w',ZIP_DEFLATED) as target:
        for entry in source.infolist():
            value=source.read(entry.filename)
            target.writestr(entry.filename,transform(value) if entry.filename==member else value)
    return result.getvalue()


class ExcelCourseTests(unittest.TestCase):
    setUp=round3.RoundThreeTests.setUp
    register=round3.RoundThreeTests.register
    upload=round3.RoundThreeTests.upload
    state=round3.RoundThreeTests.state
    term=round3.RoundThreeTests.term
    plan=round3.RoundThreeTests.plan
    commit=round3.RoundThreeTests.commit

    def preview_xlsx(self, data=None):
        term=self.term()
        file=self.upload(data or course_import.xlsx_template(True),'合成课表.xlsx')
        response=self.client.post('/api/courses/import/preview',json={
            'file_id':file['id'],'semester_id':term,'revision':self.state()['revision']})
        self.assertEqual(response.status_code,200,response.text)
        return file,response.json()

    def test_templates_and_sparse_numeric_cells(self):
        for example in (False,True):
            response=self.client.get('/api/courses/import/template',params={'format':'xlsx','example':str(example).lower()})
            self.assertEqual(response.status_code,200)
            rows,_=attachments.xlsx_rows(response.content)
            self.assertEqual(rows[0][1],course_import.HEADERS)
            self.assertEqual(len(rows),2 if example else 1)
        # Standard spreadsheets omit empty optional trailing cells and store time as fractions.
        def sparse(xml):
            text=xml.decode()
            start=text.index('<row r="2">')
            text=text[:start]+'''<row r="2"><c r="A2" t="inlineStr"><is><t>合成数学</t></is></c><c r="B2" t="inlineStr"><is><t>星期一</t></is></c><c r="C2"><v>0.3333333333333333</v></c><c r="D2"><v>0.3958333333333333</v></c><c r="E2"><v>1</v></c><c r="F2"><v>18</v></c><c r="G2" t="inlineStr"><is><t>每周</t></is></c></row></sheetData></worksheet>'''
            return text.encode()
        raw=rewrite(course_import.xlsx_template(True),'xl/worksheets/sheet1.xml',sparse)
        raw=rewrite(raw,'xl/_rels/workbook.xml.rels',lambda x:x.replace(b'Target="worksheets/',b'Target="/xl/worksheets/'))
        rows,_=course_import.parse_xlsx(raw,{'weeks':18})
        self.assertFalse(rows[0]['errors'])
        self.assertEqual((rows[0]['course']['start'],rows[0]['course']['end']),('08:00','09:30'))
        self.assertEqual(rows[0]['course']['teacher'],'')

    def test_reordered_columns_and_shared_strings(self):
        raw=course_import.xlsx_template(True)
        # Swap the time columns with name/weekday; numeric time follows the header.
        def reorder(xml):
            import xml.etree.ElementTree as ET
            ns='http://schemas.openxmlformats.org/spreadsheetml/2006/main'
            root=ET.fromstring(xml)
            for row in root.findall('.//{'+ns+'}row'):
                number=row.attrib['r']
                for cell in row:
                    column=cell.attrib['r'][0]
                    target={'A':'C','B':'D','C':'A','D':'B'}.get(column,column)
                    cell.attrib['r']=target+number
                    if number=='2' and column in ('C','D'):
                        cell.attrib.pop('t',None)
                        for child in list(cell):cell.remove(child)
                        ET.SubElement(cell,'{'+ns+'}v').text='0.3333333333333333' if column=='C' else '0.3958333333333333'
            return ET.tostring(root,encoding='utf-8')
        raw=rewrite(raw,'xl/worksheets/sheet1.xml',reorder)
        rows,_=course_import.parse_xlsx(raw,{'weeks':18})
        self.assertFalse(rows[0]['errors'])
        self.assertEqual(rows[0]['course']['name'],'示例课程')
        self.assertEqual(rows[0]['course']['start'],'08:00')
        # Shared strings are used by Excel and WPS; preserve their Chinese contents.
        raw=rewrite(course_import.xlsx_template(True),'xl/worksheets/sheet1.xml',lambda x:x.replace(
            '<c r="A2" t="inlineStr"><is><t xml:space="preserve">示例课程</t></is></c>'.encode(),b'<c r="A2" t="s"><v>0</v></c>'))
        output=io.BytesIO()
        with ZipFile(io.BytesIO(raw)) as source,ZipFile(output,'w',ZIP_DEFLATED) as target:
            for item in source.infolist():target.writestr(item.filename,source.read(item.filename))
            target.writestr('xl/sharedStrings.xml','<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>合成共享文字</t></si></sst>'.encode())
        rows,_=course_import.parse_xlsx(output.getvalue(),{'weeks':18})
        self.assertEqual(rows[0]['course']['name'],'合成共享文字')

    def test_confirm_idempotence_cancel_and_ownership(self):
        file,preview=self.preview_xlsx()
        self.assertEqual(self.state()['courses'],[])
        self.assertFalse(preview['has_errors'])
        with TestClient(__import__('server').app) as other:
            self.register(other,'excel_other')
            self.assertEqual(other.get('/api/files/'+file['id']+'/download').status_code,404)
            response=other.post('/api/courses/import/preview',json={
                'file_id':file['id'],'semester_id':preview['semester_id'],'revision':0})
            self.assertEqual(response.status_code,404)
            self.assertEqual(other.post('/api/courses/import/plan',json={'preview_id':preview['preview_id']}).status_code,404)
        self.assertEqual(self.client.request('DELETE','/api/courses/import/'+preview['preview_id'],json={}).status_code,200)
        self.assertEqual(self.state()['courses'],[])
        response=self.client.post('/api/courses/import/preview',json={
            'file_id':file['id'],'semester_id':preview['semester_id'],'revision':self.state()['revision']})
        plan=self.plan(response.json());receipt=self.commit(plan)
        self.assertEqual(receipt['changed'],1)
        self.assertEqual(self.commit(plan),receipt)
        self.assertEqual(len(self.state()['courses']),1)
        again=self.client.post('/api/courses/import/preview',json={
            'file_id':file['id'],'semester_id':preview['semester_id'],'revision':self.state()['revision']}).json()
        self.assertEqual(again['rows'][0]['default_action'],'duplicate')

    def test_bad_rows_do_not_partially_import(self):
        raw=rewrite(course_import.xlsx_template(True),'xl/worksheets/sheet1.xml',lambda x:x.replace(b'08:00',b'25:99'))
        _,preview=self.preview_xlsx(raw)
        self.assertTrue(preview['has_errors'])
        self.assertEqual(preview['rows'][0]['line'],2)
        self.assertEqual(preview['rows'][0]['errors'][0]['field'],'开始时间')
        self.assertEqual(self.client.post('/api/courses/import/plan',json={'preview_id':preview['preview_id']}).status_code,400)
        self.assertEqual(self.state()['courses'],[])

    def test_unsafe_workbooks_rejected_without_upload_residue(self):
        base=course_import.xlsx_template(True)
        cases=[b'not an Excel file',
            rewrite(base,'xl/worksheets/sheet1.xml',lambda x:x.replace(b'<is><t xml:space="preserve">',b'<f>1+1</f><is><t xml:space="preserve">',1)),
            rewrite(base,'xl/worksheets/sheet1.xml',lambda x:x.replace(b'r="A2"',b'r="J2"')),
            rewrite(base,'xl/_rels/workbook.xml.rels',lambda x:x.replace(b'Target="worksheets/sheet1.xml"',b'Target="https://example.invalid/a" TargetMode="External"')),
            rewrite(base,'xl/worksheets/sheet1.xml',lambda x:x.replace(b'<sheetData>',b'<!DOCTYPE x [<!ENTITY y "bad">]><sheetData>'))]
        for raw in cases:
            with self.subTest(size=len(raw)):
                self.upload(raw,'unsafe.xlsx',status=415 if raw==cases[0] or raw in (cases[3],cases[4]) else 400)
                self.assertEqual(self.client.get('/api/files').json()['files'],[])
                self.assertEqual(list((self.root/'attachments'/'pending').iterdir()),[])
                self.assertEqual(list((self.root/'attachments'/'objects').iterdir()),[])
        self.upload(base,'legacy.xls',status=415)


if __name__=='__main__':
    unittest.main()
