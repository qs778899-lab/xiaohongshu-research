"""Isolated rendered-image tests, no live account or external requests."""
import base64
import os
from pathlib import Path
import unittest


class LoadedImageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.pw=sync_playwright().start()
        cls.browser=cls.pw.chromium.launch(headless=True,executable_path=os.environ.get('XHS_TEST_CHROMIUM'))
        cls.script=Path(__file__).with_name('xhs_loaded_image_dom.mjs').read_text().replace('export function','function')

    @classmethod
    def tearDownClass(cls):cls.browser.close();cls.pw.stop()

    def setUp(self):
        self.context=self.browser.new_context();self.addCleanup(self.context.close)
        self.requests=[]
        def route(r):
            self.requests.append(r.request.url)
            if r.request.url.endswith('/pixel.png'):
                r.fulfill(status=200,headers={'Access-Control-Allow-Origin':'*'},content_type='image/png',body=base64.b64decode(
                    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aB1sAAAAASUVORK5CYII='))
            else:r.fulfill(status=200,content_type='text/html; charset=utf-8',body='''<div class=note-detail-mask><div class=swiper-slide>
                <img crossorigin=anonymous src=https://test.xhscdn.com/pixel.png></div></div>''')
        self.context.route('**/*',route)
        self.page=self.context.new_page();self.page.goto('https://www.xiaohongshu.com/explore/'+'a'*24)
        self.page.wait_for_function('document.querySelector("img").complete')
        self.other=self.context.new_page();self.other.goto('https://example.test/other')
        self.other.evaluate("document.body.innerHTML='<input value=kept>';window.state=42")
        self.opts=dict(noteId='a'*24,kind='body',imageUrl='https://test.xhscdn.com/pixel.png')

    def run_image(self,**opts):
        code='o=>{const GUARD=()=>({uid:"'+ 'b'*24 +'",url:location.href});'+self.script+';return loadedImageDom(o)}'
        return self.page.evaluate(code,{**self.opts,**opts})

    def test_decoded_pixels_without_network_or_other_tab_change(self):
        before=len(self.requests);r=self.run_image()
        self.assertEqual((r['width'],r['height']),(1,1));self.assertTrue(r['pngDataUrl'].startswith('data:image/png;base64,'))
        self.assertEqual(len(self.requests),before)
        self.assertEqual(self.other.evaluate('[state,document.querySelector("input").value]'),[42,'kept'])
        self.assertFalse(r['visualReviewPerformed'])

    def test_wrong_url_note_and_kind(self):
        for change in [dict(imageUrl='https://test.xhscdn.com/absent'),dict(noteId='c'*24),dict(kind='video'),dict(imageUrl='http://test.xhscdn.com/pixel.png')]:
            self.assertIn('error',self.run_image(**change))

    def test_duplicate_nodes_same_resource(self):
        self.page.evaluate('document.querySelector(".swiper-slide").append(document.querySelector("img").cloneNode())')
        self.page.wait_for_function('[...document.images].every(e=>e.complete)')
        self.assertEqual(self.run_image()['duplicateDomNodes'],2)

    def test_comment_scope_requires_stable_id(self):
        self.assertEqual(self.run_image(kind='comment',commentId='d'*24)['error'],'LOADED_IMAGE_COMMENT_NOT_UNIQUE')
        self.page.evaluate('''()=>{const img=document.querySelector('img');const p=document.createElement('div');p.className='parent-comment';
            const r=document.createElement('div');r.className='comment-item';r.id='comment-'+"d".repeat(24);r.append(img);p.append(r);document.querySelector('.note-detail-mask').append(p);}''')
        r=self.run_image(kind='comment',commentId='d'*24)
        self.assertEqual(r['commentId'],'d'*24)

    def test_account_guard_is_not_ignored(self):
        source=self.script
        r=self.page.evaluate('o=>{const GUARD=()=>({error:"ACCOUNT_MISMATCH"});'+source+';return loadedImageDom(o)}',self.opts)
        self.assertEqual(r,{'error':'ACCOUNT_MISMATCH'})

    def test_inventory_is_not_a_pixel_review(self):
        r=self.run_image(inspectOnly=True)
        self.assertTrue(r['inventoryOnly']);self.assertFalse(r['visualReviewPerformed'])
        self.assertNotIn('pngDataUrl',r)
        self.assertEqual(r['imageObservations'][0]['url'],self.opts['imageUrl'])

    def test_inventory_document_and_url_are_required_to_still_match(self):
        origin=self.page.evaluate('performance.timeOrigin');url=self.page.url
        self.assertIn('pngDataUrl',self.run_image(documentTimeOrigin=origin,inventoryUrl=url))
        for change in [dict(documentTimeOrigin=origin+1),dict(documentTimeOrigin=0),
                       dict(documentTimeOrigin=str(origin)),dict(inventoryUrl=url+'?changed=1')]:
            self.assertEqual(self.run_image(**change)['error'],'LOADED_IMAGE_DOCUMENT_CHANGED')


if __name__=='__main__':unittest.main()
