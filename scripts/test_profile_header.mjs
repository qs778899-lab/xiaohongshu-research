import assert from 'node:assert/strict';
import vm from 'node:vm';
import {profileHeaderDom} from './xhs_profile_header.mjs';
import {buildProfileHeaderExpression,buildProfileNoteLinksExpression} from './xhs_bridge_driver.mjs';
const profile='4'.repeat(24),url='https://www.xiaohongshu.com/user/profile/'+profile;
let checks=0;
function capture(options={}) {
 const calls=[];
 const element=(text,hidden=false)=>({innerText:text,isConnected:true,parentElement:null,
  getClientRects:()=>hidden?[]:[{}],getBoundingClientRect:()=>({width:320,height:40}),
  scrollHeight:40,clientHeight:40,scrollWidth:320,clientWidth:320});
 const name=element('Synthetic student'),bio=element(options.bio??'Fictional University A; dental doctoral student');
 const tag=element('Fictional University A');
 if(options.clipped)bio.scrollHeight=80;
 if(options.hiddenBio)bio.getClientRects=()=>[];
 const root=element('',options.hidden);name.parentElement=root;bio.parentElement=root;tag.parentElement=root;
 root.querySelectorAll=selector=>{
  calls.push(selector);
  if(selector.includes('.user-name'))return options.names??[name];
  if(selector.includes('.user-desc'))return options.noBio?[]:[bio];
  if(selector.includes('.user-tags'))return [tag];
  throw new Error('UNRELATED_HEADER_SCOPE');
 };
 const me=element('我');me.href='https://www.xiaohongshu.com/user/profile/'+(options.account??'1'.repeat(24));
 const otherMe=element('我');otherMe.href='https://www.xiaohongshu.com/user/profile/'+'9'.repeat(24);
 const challenge=element('验证');
 const tab=element(options.tab??'笔记');
 const grid=element('');grid.getBoundingClientRect=()=>({width:900,height:0});grid.scrollHeight=500;
 const specs=options.cards??[{id:'2'.repeat(24),text:'Synthetic follow-up'}];
 const links=specs.map(spec=>{
  const card=element(spec.text??'Synthetic');card.parentElement=grid;
  if(spec.hidden)card.hiddenStyle=true;
  const a=element('');a.parentElement=card;
  a.href=spec.url??('https://www.xiaohongshu.com/explore/'+spec.id+'?source=synthetic');
  a.closest=()=>card;
  return a;
 });
 grid.querySelectorAll=()=>links;grid.contains=card=>card.parentElement===grid;
 const frame=element('');frame.getBoundingClientRect=()=>({left:0,right:900,width:900,height:600});
 const panel=element('');panel.getBoundingClientRect=()=>({left:0,right:900,width:900,height:800});
 const panelParent=element('');panel.parentElement=panelParent;
 grid.closest=selector=>selector==='.feeds-tab-container'?frame:panel;
 const adjacent=element('');adjacent.scrollHeight=500;
 const adjacentPanel=element('');adjacentPanel.parentElement=panelParent;adjacentPanel.getBoundingClientRect=()=>({left:options.ambiguousFeeds?0:1000,right:options.ambiguousFeeds?900:1900,width:options.invalidAdjacentGeometry?NaN:900,height:800});
 const otherTab=element('收藏'),tabGroup=element('');tab.parentElement=tabGroup;otherTab.parentElement=tabGroup;
 tabGroup.querySelectorAll=()=>[tab,otherTab];
 frame.querySelectorAll=()=>options.reversedPanels?[adjacentPanel,panel]:[panel,adjacentPanel];
 adjacent.closest=selector=>selector==='.feeds-tab-container'?(options.missingAdjacentFrame?null:frame):adjacentPanel;
 adjacent.querySelectorAll=()=>{throw new Error('UNSELECTED_TAB_CONTENT_READ');};
 const document={hidden:!!options.hiddenDocument,querySelectorAll:selector=>{
  if(selector==='a[href*="/user/profile/"]')return options.conflictingMe?[me,otherMe]:[me];
  if(selector.startsWith('.login-container'))return options.restricted?[challenge]:[];
  if(options.links && selector.startsWith('.user-page .reds-tab-item'))return options.noTab?[]:[tab];
  if(options.links && selector==='.user-page .feeds-container')return options.onlyAdjacent?[adjacent]:options.adjacentFeed?[grid,adjacent]:[grid];
  if(!['.user-page .user-info','.user-page .user','.user-page .user-header','.user-page .profile-header'].includes(selector))
   throw new Error('UNRELATED_DOCUMENT_SCOPE');
  return options.ambiguous?[root,root]:[root];
 }};
 const context={document,location:{href:options.url??url},URL,
  window:{innerWidth:1280,innerHeight:720},
  getComputedStyle:e=>({display:options.hiddenStyle||e?.hiddenStyle?'none':'block',visibility:'visible',opacity:'1'})};
 const code=options.links?buildProfileNoteLinksExpression({profileId:profile,uid:'1'.repeat(24),
   expectedPath:'/user/profile/'+profile,backgroundText:options.backgroundText===true}):options.guarded?buildProfileHeaderExpression({profileId:profile,uid:'1'.repeat(24),
   expectedPath:'/user/profile/'+profile,backgroundText:options.backgroundText===true}):
   '('+profileHeaderDom.toString()+')('+JSON.stringify({profileId:profile})+')';
 const result=vm.runInNewContext(code,context);
 return {result,calls};
}
{
 const {result,calls}=capture();assert.equal(result.header.name,'Synthetic student');
 assert.equal(result.header.bio,'Fictional University A; dental doctoral student');
 assert.equal(result.profile_id,profile);assert.equal(result.scope,'public_profile_header_only');
 assert.equal(result.author_history_read,false);assert.equal(result.semantic_reviewed,false);
 assert.ok(!calls.some(x=>/feeds|note-item|comment/.test(x)));checks++;
}
for(const options of [{hidden:true},{hiddenStyle:true},{hiddenBio:true},{ambiguous:true}]) {
 assert.equal(capture(options).result.error,'PROFILE_HEADER_NOT_READY');checks++;
}
for(const bad of ['https://example.com/user/profile/'+profile,
                  'https://www.xiaohongshu.com/explore/'+'2'.repeat(24),
                  url.replace(profile,'5'.repeat(24)),url+'?error_code=300017']) {
 const {result,calls}=capture({url:bad});assert.equal(result.error,'PROFILE_TARGET_REQUIRED');
 assert.equal(calls.length,0);checks++;
}
{
 const {result}=capture({clipped:true});assert.equal(result.header.bio_may_be_clipped,true);
 assert.equal(result.author_history_read,false);checks++;
}
{
 const {result}=capture({bio:''});assert.equal(result.header.bio,'');checks++;
}
{
 const {result}=capture({noBio:true});assert.equal(result.header.bio,null);
 assert.equal(result.header.bio_element_present,false);checks++;
}
console.log('PASS: '+checks+' synthetic independent public-header component cases');
for(const [options,error] of [[{account:'9'.repeat(24)},'ACCOUNT_MISMATCH'],
 [{restricted:true},'ACCESS_STOP'],[{url:url.replace(profile,'5'.repeat(24))},'TARGET_MISMATCH'],
 [{hiddenDocument:true},'TARGET_NOT_VISIBLE']]) {
 const {result,calls}=capture({...options,guarded:true});assert.equal(result.error,error);
 assert.equal(calls.length,0,'unconfirmed guard never reads header');checks++;
}
{
 const {result}=capture({guarded:true,hiddenDocument:true,backgroundText:true});
 assert.equal(result.header.name,'Synthetic student');assert.equal(result.uid,'1'.repeat(24));
 assert.equal(result.author_history_read,false);checks++;
}
console.log('PASS: '+checks+' total header and real guarded-expression cases');

{
 const {result}=capture({links:true,backgroundText:true,hiddenDocument:true});
 assert.equal(result.kind,'rendered_public_profile_note_links_v1');assert.equal(result.items.length,1);
 assert.equal(result.items[0].text,'Synthetic follow-up');assert.match(result.items[0].url,/source=synthetic$/);
 assert.equal(result.author_history_read,false);assert.equal(result.traversal_performed,false);checks++;
}
for(const [options,error] of [[{tab:'收藏'},'PROFILE_NOTES_TAB_UNCONFIRMED'],
 [{noTab:true},'PROFILE_NOTES_TAB_UNCONFIRMED'],[{account:'9'.repeat(24)},'ACCOUNT_MISMATCH'],
 [{restricted:true},'ACCESS_STOP'],[{hiddenDocument:true},'TARGET_NOT_VISIBLE']]){
 assert.equal(capture({links:true,...options}).result.error,error);checks++;
}
{
 const n='2'.repeat(24),own='https://www.xiaohongshu.com/user/profile/'+profile+'/'+n;
 const cards=[{id:n,url:own},{id:n},{id:'3'.repeat(24),hidden:true},
  {url:'https://example.com/explore/'+'5'.repeat(24)},
  {url:'https://www.xiaohongshu.com/user/profile/'+'6'.repeat(24)+'/'+'7'.repeat(24)}];
 const {result}=capture({links:true,cards});assert.equal(result.items.length,1);
 assert.equal(result.items[0].url,own);checks++;
}
{
 const cards=Array.from({length:55},(_,i)=>({id:(i+100).toString(16).padStart(24,'0'),text:'Synthetic '+i}));
 const {result}=capture({links:true,cards});assert.equal(result.items.length,50);
 assert.equal(result.truncated,true);assert.equal(result.author_history_read,false);checks++;
}
console.log('PASS: '+checks+' total guarded profile header and note-link cases');
{
 assert.equal(capture({links:true,conflictingMe:true}).result.error,'ACCOUNT_MISMATCH');checks++;
 const text='x'.repeat(1999)+'😀'+'y',result=capture({links:true,cards:[{id:'2'.repeat(24),text}]}).result;
 assert.equal(Array.from(result.items[0].text).length,2000);assert.ok(result.items[0].text.endsWith('😀'));
 assert.equal(result.items[0].text_truncated,true);checks++;
}
console.log('PASS: '+checks+' profile cases including ambiguous identity and Unicode boundary');
{
 assert.equal(capture({links:true,adjacentFeed:true}).result.items.length,1);checks++;
 assert.equal(capture({links:true,adjacentFeed:true,ambiguousFeeds:true}).result.items.length,1);checks++;
 assert.equal(capture({links:true,onlyAdjacent:true}).result.error,'PROFILE_LINKS_NOT_READY');checks++;
 assert.equal(capture({links:true,adjacentFeed:true,missingAdjacentFrame:true}).result.error,'PROFILE_LINKS_NOT_READY');checks++;
 assert.equal(capture({links:true,adjacentFeed:true,invalidAdjacentGeometry:true}).result.error,'PROFILE_LINKS_NOT_READY');checks++;
 assert.equal(capture({links:true,adjacentFeed:true,reversedPanels:true}).result.error,'PROFILE_LINKS_NOT_READY');checks++;
}
console.log('PASS: '+checks+' profile cases including selected horizontal tab panel');
