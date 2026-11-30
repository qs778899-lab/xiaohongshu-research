import assert from 'node:assert/strict';
import vm from 'node:vm';
import {profileHeaderDom} from './xhs_profile_header.mjs';
import {buildProfileHeaderExpression} from './xhs_bridge_driver.mjs';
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
 const challenge=element('验证');
 const document={hidden:!!options.hiddenDocument,querySelectorAll:selector=>{
  if(selector==='a[href*="/user/profile/"]')return [me];
  if(selector.startsWith('.login-container'))return options.restricted?[challenge]:[];
  if(!['.user-page .user-info','.user-page .user','.user-page .user-header','.user-page .profile-header'].includes(selector))
   throw new Error('UNRELATED_DOCUMENT_SCOPE');
  return options.ambiguous?[root,root]:[root];
 }};
 const context={document,location:{href:options.url??url},URL,
  window:{innerWidth:1280,innerHeight:720},
  getComputedStyle:()=>({display:options.hiddenStyle?'none':'block',visibility:'visible',opacity:'1'})};
 const code=options.guarded?buildProfileHeaderExpression({profileId:profile,uid:'1'.repeat(24),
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
