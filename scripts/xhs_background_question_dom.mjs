// Page-local form interaction only. No focus(), native input, network or app API.
export function questionDom(o) {
  const fail=error=>({error});
  const laidOut=e=>e?.isConnected && e.getClientRects().length>0 &&
    getComputedStyle(e).display!=='none' && getComputedStyle(e).visibility!=='hidden';
  const url=new URL(location.href);
  if(url.origin!=='https://www.xiaohongshu.com' || url.pathname!=='/explore/'+o.noteId)
    return fail('QUESTION_TARGET_CHANGED');
  if(url.searchParams.has('error_code') || [...document.querySelectorAll('.login-container,.login-modal,.captcha-container,[role="dialog"]')]
    .some(e=>laidOut(e)&&/登录|验证|访问限制|请求太频繁/.test(e.innerText)))return fail('ACCESS_STOP');
  const ids=new Set([...document.querySelectorAll('a[href*="/user/profile/"]')]
    .filter(e=>e.innerText?.trim()==='我').map(e=>e.href.match(/\/user\/profile\/([a-f0-9]{24})/)?.[1]));
  if(ids.size!==1 || !ids.has(o.uid))return fail('ACCOUNT_MISMATCH');
  const scopes=[...document.querySelectorAll('.note-detail-mask')].filter(laidOut);
  if(scopes.length!==1)return fail('QUESTION_SINGLE_NOTE_REQUIRED');
  const scope=scopes[0];
  const authors=new Set([...scope.querySelectorAll('.author a[href*="/user/profile/"],.author-wrapper a[href*="/user/profile/"]')]
    .filter(e=>!e.closest('.comments-container,.comment-item,.comment-item-sub'))
    .map(e=>e.href.match(/\/user\/profile\/([a-f0-9]{24})/)?.[1]));
  if(authors.size!==1 || !authors.has(o.authorUid))return fail('QUESTION_AUTHOR_CHANGED');
  const editors=[...scope.querySelectorAll('[contenteditable="true"]')].filter(laidOut);
  const editorInfo=editors.map(e=>({tag:e.tagName,id:e.id,classes:e.className,
    placeholder:e.getAttribute('data-placeholder')||e.getAttribute('placeholder'),text:e.innerText}));
  const buttons=[...scope.querySelectorAll('button')].filter(laidOut).filter(e=>e.innerText.trim()==='发送');
  const base={url:location.href,uid:o.uid,authorUid:o.authorUid,documentTimeOrigin:performance.timeOrigin,
    visibility:document.visibilityState,editors:editorInfo,sendButtons:buttons.length,
    foregroundRequested:false,submitAttempted:false};
  if(o.action==='probe')return {...base,formStructure:editors.map(e=>e.parentElement.outerHTML.slice(0,5000))};
  if(!['fill','submit'].includes(o.action))return fail('QUESTION_ACTION_NOT_ALLOWED');
  if(!Number.isFinite(o.documentTimeOrigin)||performance.timeOrigin!==o.documentTimeOrigin)
    return fail('QUESTION_DOCUMENT_CHANGED');
  if(editors.length!==1 || buttons.length!==1)return fail('QUESTION_FORM_NOT_UNIQUE');
  const editor=editors[0],button=buttons[0];
  // Only the ordinary top-level textbox is supported; never dismiss a reply draft.
  const parent=editor.parentElement;
  const extra=[...parent.childNodes].filter(n=>n!==editor&&n.nodeType!==8)
    .map(n=>n.textContent).join('').trim();
  if(editor.id!=='content-textarea'||!editor.classList.contains('content-input')||
    !parent.classList.contains('content-edit')||!['','评论'].includes(extra)||
    scope.querySelector('.reply-to,.reply-target,.reply-name'))return fail('QUESTION_TOP_LEVEL_FORM_REQUIRED');
  if(!/^[a-f0-9]{64}$/.test(o.attemptToken||''))return fail('QUESTION_ATTEMPT_REQUIRED');
  if(typeof o.message!=='string'||!o.message.trim()||o.message.length>300||/[\r\n]/.test(o.message))
    return fail('QUESTION_MESSAGE_REQUIRED');
  if(o.action==='fill') {
    if(editor.textContent.trim())return fail('QUESTION_EXISTING_DRAFT');
    editor.textContent=o.message;
    editor.dataset.xhsQuestionAttempt=o.attemptToken;
    editor.dispatchEvent(new InputEvent('input',{bubbles:true,inputType:'insertText',data:o.message}));
    return {...base,filled:editor.textContent===o.message};
  }
  if(editor.textContent!==o.message||editor.dataset.xhsQuestionAttempt!==o.attemptToken)
    return fail('QUESTION_DRAFT_CHANGED');
  if(button.disabled || button.getAttribute('aria-disabled')==='true'||/disabled/.test(button.className))
    return fail('QUESTION_SEND_DISABLED');
  // The runner durably consumes the attempt BEFORE calling this one click.
  delete editor.dataset.xhsQuestionAttempt;
  button.click();
  return {...base,submitAttempted:true,publicationConfirmed:false,resendPermitted:false};
}
