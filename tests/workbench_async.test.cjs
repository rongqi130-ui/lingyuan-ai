'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../frontend/app.js'), 'utf8');
function deferred() {
  let resolve, reject;
  const promise = new Promise((ok, fail) => {resolve = ok; reject = fail;});
  return {promise, resolve, reject};
}
function fixture() {
  const elements = new Map(), posts = [], fetches = [], notifications = [];
  const get = id => {
    if (!elements.has(id)) elements.set(id, {
      value: '', hidden: false, disabled: false, textContent: '', files: [],
      classList: { toggle(){}, remove(){}, add(){} }, setAttribute(){}, removeAttribute(){},
      addEventListener(name, fn){this[name] = fn;}, focus(){}, close(){}, showModal(){}, reset(){},
      replaceChildren(){}, querySelector(){return null;}, append(){}, pause(){}, load(){},
      dispatchEvent(){}, reportValidity(){return true;}
    });
    return elements.get(id);
  };
  const ctx = {
    document: {addEventListener(){},getElementById:get, querySelectorAll:()=>[], querySelector:(s)=> s.includes('ratio') ? {value:'1024,1024',dispatchEvent(){}} : {}},
    window:{addEventListener(){},dispatchEvent(){},history:{replaceState(){}}},
    location:{hash:'#create',protocol:'http:',host:'test'}, Event:class {},
    crypto:{randomUUID:()=> 'mock-id'}, clearTimeout(){}, setTimeout(){return 1;}, setInterval(){},
    fetch(url){ const d=deferred(); fetches.push({...d,url}); return d.promise; }
  };
  // Execute actual script, suppress only initial automatic network calls.
  vm.createContext(ctx);
  vm.runInContext(source.replace(/\binit\(\);\s*$/, '') + `
    refreshProfile = () => {};
    post = (url, body) => externalPost(url,body);
    toast = (message) => externalToast(message);
    readFile = async blob => blob;
    showJob = job => {state.job=job; shown.push(job.id);};
    watchJob = id => {watched.push(id);};
    globalThis.controls = {state,setUser,generate,reuse,loadLoginRecords,clearInput};
  `,ctx);
  ctx.externalPost = (url,body) => {const d=deferred();posts.push({...d,url,body});return d.promise;};
  ctx.externalToast = message => notifications.push(message);
  ctx.shown=[]; ctx.watched=[];
  get('mode').value='text_to_image'; get('quality').value='standard';
  get('prompt').value='new prompt'; get('steps').value='8'; get('duration').value='3'; get('variation').value='random';
  ctx.controls.setUser({id:1,username:'Alice'});
  return { ...ctx.controls, get, posts, fetches, notifications, shown:ctx.shown, watched:ctx.watched };
}
test('stale generation completion cannot show old job or unlock new submit', async () => {
  const f=fixture();
  const first=f.generate();
  f.setUser(null); f.setUser({id:2,username:'Bob'}); f.get('prompt').value='new prompt';
  const second=f.generate();
  assert.equal(f.posts.length,2);
  f.posts[0].resolve({id:'old'});
  await first;
  assert.deepEqual(f.shown,[]);
  assert.equal(f.get('generate-button').disabled,true);
  f.posts[1].resolve({id:'new'});
  await second;
  assert.deepEqual(f.shown,['new']);
  assert.deepEqual(f.watched,['new']);
  assert.equal(f.get('generate-button').disabled,false);
});
test('stale video reuse cannot restore private input or overwrite a later choice', async () => {
  const f=fixture();
  const ref = {id:'old',mode:'image_to_video',input_url:'/old',prompt:'old prompt',width:832,height:480,steps:35,seed:'3',frames:81};
  const old = f.reuse(ref);
  f.setUser(null); f.setUser({id:2,username:'Bob'});
  f.get('prompt').value='new prompt';
  f.fetches[0].resolve({ok:true,blob:async()=> 'data:image/png;base64,OLD'});
  await old;
  assert.equal(f.get('prompt').value,'new prompt');
  assert.equal(f.state.inputData,null);
  assert.equal(f.get('input-preview').hidden,true);
});
test('later reuse wins while older first-frame read is in flight', async () => {
  const f=fixture();
  const job = i => ({mode:'image_to_video',input_url:'/'+i,prompt:i,width:832,height:480,steps:35,seed:'3',frames:81});
  const old=f.reuse(job('old')); const fresh=f.reuse(job('new'));
  f.fetches[1].resolve({ok:true,blob:async()=> 'data:image/png;base64,NEW'}); await fresh;
  f.fetches[0].resolve({ok:true,blob:async()=> 'data:image/png;base64,OLD'}); await old;
  assert.equal(f.get('prompt').value,'new');
  assert.equal(f.state.inputData,'NEW');
});
test('old login-history 401 cannot sign out a newly logged-in account', async () => {
  const f=fixture();
  const old=f.loadLoginRecords();
  f.setUser(null); f.setUser({id:2,username:'Bob'});
  f.fetches[0].resolve({ok:false,status:401,json:async()=>({detail:'expired'})});
  await old;
  assert.equal(f.state.user?.id,2);
});

test('old polling error cannot stop a later job watcher', async () => {
  const timers = [], sockets = [];
  const pending = deferred();
  const state = {watchId:0, user:{id:1},socket:null,watchTimer:null};
  const sourcePart = source.slice(source.indexOf('function stopWatching('),source.indexOf('async function reuse('));
  const controls = vm.runInNewContext(sourcePart+'\n({watchJob,stopWatching})', {
    state, clearTimeout(){}, setTimeout(fn){timers.push(fn); return timers.length;},
    location:{protocol:'http:',host:'test'}, WebSocket:class {
      constructor(){sockets.push(this);}
      close(){}
    }, api:()=>pending.promise, showJob(){}, terminal:()=>false, collectionOpen:()=>false, toast(){}
  });
  controls.watchJob('old');
  for(let i=0;i<3;i++){ sockets.at(-1).onclose(); timers.at(-1)(); }
  sockets.at(-1).onclose(); // fourth disconnect starts HTTP polling
  controls.watchJob('new');
  const currentVersion = state.watchId;
  pending.reject(Object.assign(new Error('old job missing'),{status:404}));
  await Promise.resolve();
  await Promise.resolve();
  assert.equal(state.watchId,currentVersion);
  assert.equal(state.socket,sockets.at(-1));
});
