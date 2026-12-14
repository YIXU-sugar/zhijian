const el = id => document.getElementById(id);
let currentJob = null, timer = null;
async function request(url,options) {
  const response = await fetch(url,options); const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '请求失败，请检查输入');
  return data;
}
function showPdf(target,url,title) {
  const frame=document.createElement('iframe'); frame.src=url; frame.title=title;
  target.classList.remove('empty','page-reader'); target.replaceChildren(frame);
}
async function loadHistory() {
  try {
    const data=await request('/api/jobs'); el('history').replaceChildren();
    for(const job of data.items) {
      const button=document.createElement('button');button.className='history-item';
      button.textContent=`${job.title} · ${job.total} 页`;button.onclick=()=>{el('library').hidden=true;openJob(job.id);};
      const row=document.createElement('div');row.style.cssText='display:flex;align-items:center;gap:8px';button.style.flex='1';button.style.minWidth='0';
      const remove=document.createElement('button');remove.textContent='删除';remove.setAttribute('aria-label',`删除论文 ${job.title}`);remove.style.cssText='flex-shrink:0;color:#946359;font-size:12px;padding:7px';
      remove.onclick=async()=>{remove.disabled=true;try{await request(`/api/jobs/${job.id}`,{method:'DELETE'});if(currentJob===job.id){clearTimeout(timer);currentJob=null;localStorage.removeItem('paper-job');el('title').textContent='留一点时间，读懂一篇论文。';el('original').replaceChildren();el('translated').replaceChildren();el('download').hidden=true;el('processing').hidden=true;el('chat-paper-title').textContent='请先打开一篇论文';chatLog.replaceChildren();el('status').textContent='论文已从书架移除，本地文件仍保留。';}await loadHistory();}catch(error){el('status').textContent=error.message;}finally{remove.disabled=false;}};
      row.append(button,remove);el('history').append(row);
    }
    if(!data.items.length) el('history').textContent='书架还是空的，上传第一篇论文吧。';
    return data.items;
  } catch(error) {el('status').textContent=error.message;return [];}
}
async function poll(id) {
  clearTimeout(timer);
  try {
    const job=await request(`/api/jobs/${id}`); if(currentJob!==id)return;
    el('title').textContent=job.title;
    el('chat-paper-title').textContent=job.title;el('chat-paper-title').title=job.title;
    el('question-page').max=job.total;
    if(job.engine!=='babeldoc'){el('processing').hidden=true;el('status').textContent='这份是旧版任务，请重新上传以生成保留版式译本。';return;}
    if(job.status==='done') {
      el('processing').hidden=true;
      await renderOriginal(id);
      if(currentJob!==id)return;
      showPdf(el('translated'),`/api/jobs/${id}/translated-pdf#view=FitH`,'中文译文');
      el('download').href=`/api/jobs/${id}/translated-pdf`;el('download').hidden=false;
      el('status').textContent=`译本已就绪 · ${job.engine_result?.seconds ?? '—'} 秒 · 可在右上角与论文对话`;
      return;
    }
    el('processing').hidden=false;
    const stopped=['partial','failed','interrupted'].includes(job.status);
    el('progress-text').textContent=job.error || (stopped?'处理已中断，可恢复已有任务。':'正在解析版面、翻译正文并生成完整译本，完成后自动打开。');
    el('retry').hidden=!stopped;
    if(!stopped)timer=setTimeout(()=>poll(id),2500);
  }catch(error){el('processing').hidden=false;el('progress-text').textContent=`读取任务失败：${error.message}`;el('retry').hidden=false;}
}
function openJob(id){clearTimeout(timer);el('chat-paper-title').textContent='正在读取论文标题…';currentJob=id;localStorage.setItem('paper-job',id);el('processing').hidden=false;el('download').hidden=true;loadChat(id);poll(id);}
el('upload').onchange=async()=>{
  const file=el('upload').files[0];if(!file)return;
  el('upload').disabled=true;el('processing').hidden=false;el('retry').hidden=true;el('progress-text').textContent='正在上传并校验 PDF…';
  try {const form=new FormData();form.append('file',file);const data=await request('/api/jobs',{method:'POST',body:form});openJob(data.id);loadHistory();}
  catch(error){el('processing').hidden=true;el('status').textContent=`上传失败：${error.message}`;}
  finally{el('upload').disabled=false;el('upload').value='';}
};
el('retry').onclick=async()=>{if(!currentJob)return;try{await request(`/api/jobs/${currentJob}/retry`,{method:'POST'});el('retry').hidden=true;poll(currentJob);}catch(error){el('progress-text').textContent=error.message;}};
for(const name of ['chat','library']){el(`${name}-toggle`).onclick=()=>{el(name).hidden=!el(name).hidden;if(name==='library')loadHistory();};el(`${name}-close`).onclick=()=>{el(name).hidden=true;};}
for(const view of ['original','translated'])el(`${view}-tab`).onclick=()=>{el('reader').dataset.view=view;for(const other of ['original','translated'])el(`${other}-tab`).setAttribute('aria-pressed',other===view?'true':'false');};
el('mode').onchange=()=>{el('page-field').hidden=el('mode').value!=='vision';};
const paperTitle = document.createElement('p');paperTitle.id='chat-paper-title';paperTitle.textContent='请先打开一篇论文';el('chat').querySelector('.aside-head').after(paperTitle);
const chatLog = el('answer');
chatLog.setAttribute('role','log');
chatLog.setAttribute('aria-label','论文对话记录');
el('chat').insertBefore(chatLog,el('chat').querySelector('label'));
const newChatButton=document.createElement('button');newChatButton.textContent='新建对话';el('chat').querySelector('.hint').after(newChatButton);
function renderChat(chat,jobId){
  chatLog.replaceChildren();
  if(!chat.messages.length){chatLog.textContent='从一个问题开始，继续追问也可以。';return;}
  for(const message of chat.messages){
    const bubble=document.createElement('article');bubble.className=`message ${message.role}`;
    const label=document.createElement('small');const modes={paper:'论文依据',general:'通用回答',web:'联网来源',hybrid:'论文＋网络',vision:'选页图像',web_failed:'联网失败'};label.textContent=message.role==='user'?'你':`${message.model || '论文助手'} · ${modes[message.source_mode] || '历史回答'}`;
    const text=document.createElement('div');text.textContent=message.content;bubble.append(label,text);
    if(message.role==='assistant'){
      for(const item of message.evidence||[]){const button=document.createElement('button');button.textContent=`第 ${item.page} 页 · ${item.kind==='image'?'图片':item.kind==='formula_candidate'?'公式区域':'段落'} ${item.id}`;button.onclick=()=>jumpToEvidence(item.page,item.id);bubble.append(button);}
      for(const source of message.sources||[]){
        if(!/^https?:\/\//i.test(source.url))continue;
        const link=document.createElement('a');link.href=source.url;link.target='_blank';link.rel='noopener noreferrer';link.textContent=`[${source.id}] ${source.title} · ${source.date}`;link.style.cssText='display:block;font-size:12px;color:#365743;margin:8px 0';bubble.append(link);
      }
      if(message.search?.searched_at){const stamp=document.createElement('small');stamp.textContent=`检索时间：${message.search.searched_at}`;bubble.append(stamp);}
      const usage=document.createElement('small');usage.textContent=`${message.seconds} 秒 · ${message.usage?.total_tokens ?? '未知'} token`;bubble.append(usage);
      for(const page of [...new Set([...(message.citations||[]),...(message.evidence_pages||[])])]){
        const button=document.createElement('button');button.textContent=`原文第 ${page} 页`;button.onclick=()=>{jumpToEvidence(page,null);el('original-tab').click();};bubble.append(button);
      }
    }
    chatLog.append(bubble);
  }
  chatLog.scrollTop=chatLog.scrollHeight;
}
async function loadChat(id){
  chatLog.textContent='正在恢复对话…';el('citations').textContent='';
  try{const chat=await request(`/api/jobs/${id}/chat`);if(id===currentJob)renderChat(chat,id);}catch(error){if(id===currentJob)chatLog.textContent=error.message;}
}
newChatButton.onclick=async()=>{
  if(!currentJob)return;
  const jobId=currentJob;
  try{const chat=await request(`/api/jobs/${jobId}/chat/new`,{method:'POST'});if(jobId!==currentJob)return;renderChat(chat,jobId);el('citations').textContent='已开始新对话；之前的记录保存在本机归档文件中。';}catch(error){el('citations').textContent=error.message;}
};
el('ask').onclick=async()=>{
  if(!currentJob){el('citations').textContent='请先打开一篇论文。';return;}
  const question=el('question').value.trim();if(!question){el('question').focus();return;}
  const jobId=currentJob;el('ask').disabled=true;newChatButton.disabled=true;
  const pending=document.createElement('article');pending.className='message user';pending.textContent=question;chatLog.append(pending);chatLog.scrollTop=chatLog.scrollHeight;
  el('citations').textContent='正在理解问题，按需检索论文或联网搜索…';
  try{
    const data=await request(`/api/jobs/${jobId}/ask`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({question,page:Number(el('question-page').value),mode:el('mode').value})});
    if(jobId!==currentJob)return;
    renderChat(data.chat,jobId);el('question').value='';el('citations').textContent='';
  }catch(error){if(jobId===currentJob){pending.remove();el('citations').textContent=error.message;}}finally{el('ask').disabled=false;newChatButton.disabled=false;}
};
async function renderOriginal(id){
 if(id!==currentJob)return;
 showPdf(el('original'),`/api/jobs/${id}/pdf#view=FitH`,'论文原始 PDF');
}
function jumpToEvidence(page,id){
 if(!currentJob)return;
 el('original-tab').click();
 showPdf(el('original'),`/api/jobs/${currentJob}/pdf#page=${page}&view=FitH`,'论文来源页');
}
async function start(){const items=await loadHistory();const saved=new URLSearchParams(location.search).get('job')||localStorage.getItem('paper-job');if(saved&&items.some(j=>j.id===saved))openJob(saved);else if(items.length)openJob(items[0].id);}
start().catch(error=>{el('status').textContent=error.message;});

let libraryHoverTimer;
const libraryTrigger=el('library-toggle'), libraryPanel=el('library');
libraryPanel.style.top='72px';
function showLibrary(){clearTimeout(libraryHoverTimer);libraryPanel.hidden=false;loadHistory();}
function deferHideLibrary(){clearTimeout(libraryHoverTimer);libraryHoverTimer=setTimeout(()=>{if(!libraryTrigger.matches(':hover')&&!libraryPanel.matches(':hover')&&!libraryPanel.contains(document.activeElement))libraryPanel.hidden=true;},250);}
libraryTrigger.addEventListener('mouseenter',showLibrary);
libraryTrigger.addEventListener('mouseleave',deferHideLibrary);
libraryPanel.addEventListener('mouseenter',()=>clearTimeout(libraryHoverTimer));
libraryPanel.addEventListener('mouseleave',deferHideLibrary);
libraryPanel.addEventListener('focusout',deferHideLibrary);
