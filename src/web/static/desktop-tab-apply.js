(() => {
"use strict";
const fresh = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), x=>x.toString(16).padStart(2,"0")).join("");
async function post(id, action, fields) {
 const r=await fetch("/jobs/"+encodeURIComponent(id)+"/apply/"+action,{method:"POST",credentials:"same-origin",mode:"same-origin",cache:"no-store",headers:{"Content-Type":"application/x-www-form-urlencoded",Accept:"application/json"},body:new URLSearchParams(fields)});
 if(!r.ok) throw Error("Could not verify saved progress. Refresh before trying again.");
 return r.json();
}
async function start(el) {
 if(el.disabled) return;
 el.disabled=true;
 document.dispatchEvent(new CustomEvent("ajob:cache-write",{detail:"start"}));
 const notice=el.nextElementSibling;
 try {
  const r=await post(el.dataset.jobId,"confirm",{expected_status:el.dataset.expectedStatus,csrf_token:el.dataset.csrf,operation_id:fresh(),message_sent:"no",expected_view:el.closest(".job-card")?.dataset.triageStage||""});
  if(r.status!=="applied") throw Error("Application status could not be verified.");
  if(location.pathname.startsWith("/jobs/")) location.reload();
  else location.assign(el.dataset.view==="mobile"?"/?view=applied":"/?relevance=applied&selected="+encodeURIComponent(el.dataset.jobId));
 } catch(e) {notice.textContent=e.message;}
 finally {document.dispatchEvent(new CustomEvent("ajob:cache-write",{detail:"end"}));}
}
const pending=new WeakMap();
function availability(section) {
 const controls=[...section.querySelectorAll("[data-manual-toggle]")];
 const marks=controls.map(b=>b.getAttribute("aria-checked")==="true");
 controls.forEach((b,i)=>{
  b.disabled=marks[i]?marks.slice(i+1).some(Boolean):!marks.slice(0,i).every(Boolean);
  b.title=b.disabled?(marks[i]?"Uncheck later steps first":"Complete earlier steps first"):"";
 });
}
async function toggle(section,control) {
 let state=pending.get(section);
 if(!state) {state={queue:[],running:false,blocked:false,verified:new Map([...section.querySelectorAll("[data-manual-toggle]")].map(b=>[b,b.getAttribute("aria-checked")]))};pending.set(section,state);}
 if(state.blocked||control.disabled) return;
 const wanted=control.getAttribute("aria-checked")!=="true";
 control.setAttribute("aria-checked",String(wanted));state.queue.push({control,wanted});availability(section);
 if(state.running) return;
 state.running=true;
 document.dispatchEvent(new CustomEvent("ajob:cache-write",{detail:"start"}));
 const notice=section.querySelector("[data-manual-progress-notice]");
 try {
  if(!section.dataset.recordId) {
   const op=fresh();
   const r=await post(section.dataset.jobId,"confirm",{expected_status:"applied",csrf_token:section.dataset.csrf,operation_id:op,message_sent:"no"});
   if(r.status!=="applied") throw Error("Application status could not be verified.");
   section.dataset.recordId=op;
  }
  while(state.queue.length) {
   const {control:current,wanted:checked}=state.queue.shift();
   const r=await post(section.dataset.jobId,"milestone",{artifact_id:section.dataset.recordId,expected_status:"applied",csrf_token:section.dataset.csrf,milestone:current.dataset.manualToggle,recorded:checked?"yes":"no",expected_revision:section.dataset.revision});
   if(r.checked!==checked||r.recorded!==current.dataset.manualToggle||!Number.isInteger(r.revision)) throw Error("Could not verify saved progress. Refresh.");
   section.dataset.revision=String(r.revision);state.verified.set(current,String(checked));
  }
  notice.textContent="Saved";
 }catch(e){state.blocked=true;notice.textContent=e.message;section.querySelectorAll("button").forEach(b=>{b.setAttribute("aria-checked",state.verified.get(b));b.disabled=true;});}
 finally {state.running=false;document.dispatchEvent(new CustomEvent("ajob:cache-write",{detail:"end"}));}
}
document.addEventListener("click",e=>{
 const startButton=e.target.closest("[data-manual-start]");if(startButton){void start(startButton);return;}
 const control=e.target.closest("[data-manual-toggle]");if(control&&!control.disabled){const section=control.closest("[data-manual-progress]");if(section)void toggle(section,control);}
});
// Do not accept a click between HTML rendering and deferred handler setup.
// The server marks only initially allowed controls; blocked/pending stay locked.
function enableReady(){document.querySelectorAll("[data-manual-ready]").forEach(control=>{control.disabled=false;});}
enableReady();
document.addEventListener("ajob:tab-render",enableReady);
})();