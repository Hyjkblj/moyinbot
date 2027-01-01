/** Real desktop Chromium acceptance. Uses private synthetic fixture credentials. */
import fs from 'node:fs';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {randomUUID} from 'node:crypto';

const project=process.cwd();
const root=process.env.MOYIN_DESKTOP_ACCEPTANCE_ROOT;
if(!root || !path.resolve(root).startsWith(path.join(project,'outputs/') )) throw new Error('An isolated acceptance root is required');
const {chromium}=await import(path.join(project,'outputs/desktop-browser-runtime/node_modules/playwright/index.mjs'));
const fixtures=JSON.parse(fs.readFileSync(path.join(root,'private-fixtures.json'),'utf8'));
const base='http://127.0.0.1:6173';
const flowName='桌面验收流程'+randomUUID().slice(0,6);
const report={mobileTested:false,productionDataWritten:false,browser:'Chromium',steps:[],httpFailures:[],consoleErrors:[]};
const browser=await chromium.launch({headless:true});
let stage='bootstrap';
const stageFile=path.join(root,'stage.json');
const setStage=value=>{stage=value;fs.writeFileSync(stageFile,JSON.stringify({stage}),{mode:0o600});};
function python(code){return execFileSync(path.join(project,'backend/.venv/bin/python'),['-B','-c',code],{cwd:project,env:{...process.env,PYTHONDONTWRITEBYTECODE:'1',PYTHONPATH:path.join(project,'backend'),DATABASE_PATH:path.join(root,'data/app.db'),STORAGE_ROOT:path.join(root,'data')},stdio:['ignore','pipe','pipe']}).toString();}
async function checked(response,status=200){if(response.status()!==status) throw new Error(`HTTP ${response.status()} expected ${status}`);return response.json();}
async function api(context,method,url,data,status=200,key=randomUUID()){
 return checked(await context.request.fetch(base+'/api'+url,{method,data,headers:{'Idempotency-Key':key}}),status);
}
async function login(page,person){
 await page.goto(base+'/login',{waitUntil:'domcontentloaded',timeout:120000});
 await page.getByRole('button',{name:/登录/}).first().click();
 await page.locator('input[name="account-name"]').fill(person.name);
 await page.locator('input[name="account-identifier"]').fill(person.number);
 await page.locator('input[name="account-secret"]').fill(person.password);
 const logged=page.waitForResponse(r=>r.url().includes('/auth/account-login')&&r.request().method()==='POST');
 await page.locator('form button[type=submit]').click();
 if((await logged).status()!==200)throw new Error('UI login rejected private fixture');
 await page.waitForURL(url=>url.pathname!=='/login',{timeout:120000});
}
try{
 const sender=await browser.newContext({viewport:{width:1440,height:1000},reducedMotion:'reduce'});
 const receiver=await browser.newContext({viewport:{width:1440,height:1000},reducedMotion:'reduce'});
 const outsider=await browser.newContext({viewport:{width:1440,height:1000},reducedMotion:'reduce'});
 for(const [index,context] of [[0,sender],[1,outsider]]){
  const p=fixtures.students[index];
  const registered=await context.request.post(base+'/api/auth/student/register',{data:{studentNo:p.number,name:p.name,password:p.password}});
  if(registered.status()!==201){await api(context,'POST','/auth/account-login',{identifier:p.number,name:p.name,password:p.password});report.reusedPreparedAccounts=true;}
 }
 python("from app.core.database import get_connection\nwith get_connection() as db: db.execute(\"UPDATE student_accounts SET phone=printf('1999000%04d',id) WHERE account_kind='normal'\")");
 await api(sender,'POST','/auth/account-login',{identifier:fixtures.students[0].number,name:fixtures.students[0].name,password:fixtures.students[0].password});
 const a=await api(sender,'POST','/auth/user-session',{credentialChoice:'student'});
 const page=await receiver.newPage();page.setDefaultTimeout(45000);
 page.on('pageerror',error=>report.consoleErrors.push(error.name));
 page.on('response',response=>{if(response.url().includes('/api/')&&response.status()>=500)report.httpFailures.push({path:new URL(response.url()).pathname,status:response.status()});});
 setStage('real-ui-login');await login(page,fixtures.teacher);
 const b=await api(receiver,'POST','/auth/user-session',{credentialChoice:'teacher'});
 fs.writeFileSync(path.join(root,'private-subjects.json'),JSON.stringify({sender:a,receiver:b}),{mode:0o600});
 setStage('formal-task-fixture');
 const seeded=JSON.parse(python(`import json,uuid,hashlib\nfrom pathlib import Path\nfrom app.core.database import get_connection\nfrom app.services.security import utc_now_iso\npeople=json.loads(Path(${JSON.stringify(path.join(root,'private-subjects.json'))}).read_text())\na,b=people['sender'],people['receiver']\nf,v=str(uuid.uuid4()),str(uuid.uuid4())\nc={'nodes':[{'id':'form','title':'桌面填写表单','kind':'form','autoApprove':True,'infoFields':[{'id':'answer','label':'验收内容','type':'text','required':True}]}],'edges':[]}\ns=json.dumps(c,ensure_ascii=False,sort_keys=True,separators=(',',':'));now=utc_now_iso()\nwith get_connection() as db:\n db.execute(\"INSERT INTO flows(id,name,owner_id,status,draft_config,publisher_user_id,publisher_user_generation,created_at,updated_at) VALUES (?,?,?,'published',?,?,?,?,?)\",(f,${JSON.stringify(flowName)},a['userId'],s,a['userId'],a['userGeneration'],now,now))\n db.execute(\"INSERT INTO flow_versions(id,flow_id,version_no,config_snapshot,config_hash,published_by,published_at) VALUES (?,?,1,?,?,?,?)\",(v,f,s,hashlib.sha256(s.encode()).hexdigest(),a['userId'],now))\n db.execute(\"INSERT INTO flow_roster_entries(flow_id,student_no,name,status,created_at,updated_at,updated_by,receiver_user_id,receiver_user_generation,binding_state,assignment_revision,received_at) VALUES (?,NULL,?,'active',?,?,?,?,?,'bound',1,?)\",(f,b['displayName'],now,now,a['userId'],b['userId'],b['userGeneration'],now))\nprint(json.dumps({'flowId':f}))`));
 setStage('open-task');
 await page.goto(base+'/workspace?section=flows&view=received',{waitUntil:'domcontentloaded'});
 await page.getByText(flowName,{exact:true}).first().click();
 await page.getByText('桌面填写表单',{exact:true}).first().click();
 await page.getByLabel('验收内容',{exact:true}).waitFor({state:'visible'});
 const capture=page.waitForResponse(r=>r.url().includes('/sequence-events')&&r.request().method()==='POST'&&r.status()===200);
 await page.getByLabel('验收内容',{exact:true}).fill('桌面模拟数据：27软件工程3班');
 await page.getByLabel('验收内容',{exact:true}).blur();
 await capture;
 report.steps.push('canonical-receiver-ui-login','formal-task-visible','field-events-accepted');
 if(await page.getByText('填写过程采集暂未就绪',{exact:false}).count())throw new Error('Capture not ready notice remains');
 setStage('draft');
 const saved=page.waitForResponse(r=>r.request().method()==='PUT'&&r.url().includes('draft')&&r.status()===200);
 await page.getByRole('button',{name:/暂存/}).click();await saved;
 await page.reload({waitUntil:'domcontentloaded'});
 await page.getByText('桌面填写表单',{exact:true}).first().click();
 await page.getByLabel('验收内容',{exact:true}).waitFor({state:'visible'});
 if(await page.getByLabel('验收内容',{exact:true}).inputValue()!=='桌面模拟数据：27软件工程3班')throw new Error('Draft lost after reload');
 report.steps.push('draft-saved','draft-restored-after-reload');
 setStage('submit');
 const submitted=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().includes('submit')&&[200,201].includes(r.status()));
 await page.getByRole('button',{name:'提交节点',exact:true}).click();
 await page.getByRole('button',{name:'确认提交',exact:true}).click();await submitted;
 report.steps.push('formal-submit-from-browser');
 setStage('observations');
 await page.goto(base+'/workspace?section=memory',{waitUntil:'domcontentloaded'});
 await page.getByRole('tab',{name:'任务表现',exact:true}).click();
 await page.getByRole('tabpanel').filter({visible:true}).getByText(flowName,{exact:true}).first().waitFor({state:'visible'});
 await page.getByRole('tab',{name:'学习表现',exact:true}).click();
 const learnPanel=page.getByRole('tabpanel').filter({visible:true});
 const toggle=learnPanel.getByRole('checkbox');
 if(await toggle.count())await toggle.check();
 else await learnPanel.getByRole('button',{name:/开启/}).click();
 await page.getByText('评估已开启',{exact:true}).waitFor({state:'visible'});
 await page.getByRole('tab',{name:'个人时间线',exact:true}).click();
 await page.getByRole('tabpanel').filter({visible:true}).getByText(flowName,{exact:true}).first().waitFor({state:'visible'});
 report.steps.push('personal-task-performance-real-data','learning-opt-in-real-data','timeline-real-submission');
 await page.screenshot({path:path.join(root,'desktop-personal-timeline.png'),fullPage:true});
 setStage('same-browser-account-switch');
 const other=fixtures.students[1];
 await api(receiver,'POST','/auth/account-login',{identifier:other.number,name:other.name,password:other.password});
 await api(receiver,'POST','/auth/user-session',{credentialChoice:'student'});
 const oldGeneration=await receiver.request.get(base+'/api/workspace/observations',{headers:{'X-Moyin-User-Generation':b.userGeneration}});
 if(oldGeneration.status()!==409)throw new Error('Old account projection was not fenced');
 await page.reload({waitUntil:'domcontentloaded'});
 await page.getByRole('tab',{name:'任务表现',exact:true}).click();
 await page.getByText(/暂无.*任务|暂无.*流程|还没有/).first().waitFor({state:'visible'});
 if(await page.getByText(flowName,{exact:true}).count())throw new Error('Previous account task leaked after switch');
 report.steps.push('same-numeric-id-different-subject-isolated','stale-generation-409','account-switch-clears-private-view');
 if(report.httpFailures.length||report.consoleErrors.length)throw new Error('Browser recorded server or page errors');
 report.passed=true;
}catch(error){report.passed=false;report.failedStage=stage;report.errorType=error.name;report.message=String(error.message).replace(/\b(?:u_|g_)[a-f0-9]+/g,'[subject]').slice(0,250);}
finally{await browser.close();fs.writeFileSync(path.join(root,'desktop-report.json'),JSON.stringify(report,null,2),{mode:0o600});console.log(JSON.stringify(report));}
process.exitCode=report.passed ? 0 : 1;
