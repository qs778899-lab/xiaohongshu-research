"""Synthetic rendered-form integration; isolated browser, all HTTP intercepted."""
import os
from pathlib import Path
import unittest


class RenderedQuestionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest('Optional Playwright runtime is not installed')
        cls.pw = sync_playwright().start()
        launch = {'headless': True}
        if os.environ.get('XHS_TEST_CHROMIUM'):
            launch['executable_path'] = os.environ['XHS_TEST_CHROMIUM']
        cls.browser = cls.pw.chromium.launch(**launch)
        cls.source = Path(__file__).with_name('xhs_background_question_dom.mjs').read_text().replace('export function', 'function')

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        html = '''<a href="/user/profile/BBBB">我</a><div class="note-detail-mask">
          <div class="author"><a href="/user/profile/CCCC">Example author</a></div>
          <div class="content-edit"><p id="content-textarea" class="content-input" contenteditable="true"></p><span>评论</span></div>
          <button disabled>发送</button></div><script>
          window.sends=0;window.inputs=0;
          document.querySelector('p').addEventListener('input',()=>{inputs++;document.querySelector('button').disabled=false});
          document.querySelector('button').addEventListener('click',()=>{sends++;document.querySelector('p').textContent=''});
          window.focus=()=>{throw Error('Forbidden window focus')};
          HTMLElement.prototype.focus=()=>{throw Error('Forbidden element focus')};
          </script>'''.replace('BBBB', 'b'*24).replace('CCCC', 'c'*24)
        self.context.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html; charset=utf-8', body=html))
        self.page = self.context.new_page()
        self.page.goto('https://www.xiaohongshu.com/explore/'+'a'*24)
        self.other = self.context.new_page()
        self.other.goto('https://example.test/other-task')
        self.other.evaluate("document.body.innerHTML='<input value=other-task>';window.unrelated=42")
        self.opts = dict(action='probe', noteId='a'*24, uid='b'*24, authorUid='c'*24,
                         attemptToken='d'*64, message='Thanks. Which clinician did you see?')
        observation = self.run_action('probe')
        self.assertNotIn('error', observation, observation)
        self.opts['documentTimeOrigin'] = observation['documentTimeOrigin']

    def run_action(self, action, **overrides):
        return self.page.evaluate('o=>{' + self.source + ';return questionDom(o)}', dict(self.opts, action=action, **overrides))

    def test_fill_submit_once_without_focus_or_touching_other_page(self):
        self.assertFalse(self.run_action('probe')['submitAttempted'])
        self.assertTrue(self.run_action('fill')['filled'])
        self.assertTrue(self.run_action('submit')['submitAttempted'])
        self.assertEqual(self.page.evaluate('({sends,inputs})'), {'sends': 1, 'inputs': 1})
        self.assertEqual(self.run_action('submit')['error'], 'QUESTION_DRAFT_CHANGED')
        self.assertEqual(self.other.evaluate('[unrelated,document.querySelector("input").value]'), [42, 'other-task'])

    def test_existing_draft(self):
        self.page.locator('p').evaluate("e=>e.textContent='User draft'")
        self.assertEqual(self.run_action('fill')['error'], 'QUESTION_EXISTING_DRAFT')
        self.assertEqual(self.page.locator('p').text_content(), 'User draft')

    def test_reply_mode(self):
        self.page.locator('.content-edit span').evaluate("e=>e.textContent='回复 Example'")
        self.assertEqual(self.run_action('fill')['error'], 'QUESTION_TOP_LEVEL_FORM_REQUIRED')
        self.assertEqual(self.page.evaluate('inputs+sends'), 0)

    def test_changed_target_account_author_and_document(self):
        for overrides in (dict(noteId='f'*24), dict(uid='f'*24), dict(authorUid='f'*24), dict(documentTimeOrigin=42)):
            self.assertIn('error', self.run_action('fill', **overrides))
        self.assertEqual(self.page.evaluate('inputs+sends'), 0)

    def test_challenge_stops_without_send(self):
        self.run_action('fill')
        self.page.evaluate("document.body.insertAdjacentHTML('beforeend','<div class=captcha-container>请验证身份</div>')")
        self.assertEqual(self.run_action('submit')['error'], 'ACCESS_STOP')
        self.assertEqual(self.page.evaluate('sends'), 0)

    def test_user_changed_draft_after_fill(self):
        self.run_action('fill')
        self.page.locator('p').evaluate("e=>e.textContent='User revision'")
        self.assertEqual(self.run_action('submit')['error'], 'QUESTION_DRAFT_CHANGED')
        self.assertEqual(self.page.evaluate('sends'), 0)

    def test_multiple_forms(self):
        self.page.evaluate("document.querySelector('.content-edit').insertAdjacentHTML('beforeend','<p contenteditable=true>other</p>')")
        self.assertEqual(self.run_action('fill')['error'], 'QUESTION_FORM_NOT_UNIQUE')


if __name__ == '__main__':
    unittest.main()
