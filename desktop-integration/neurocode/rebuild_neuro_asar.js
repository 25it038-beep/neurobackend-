/**
 * Rebuilds C:\Users\harsh\Desktop\NEURO\resources\app.asar cleanly from the untouched backup:
 * 1. Removes Pair Device plugin from renderer (main-CC_wKzNl.js) and main (host-ClGhU6yf.js)
 * 2. Removes Servers, Providers (API keys), Secrets, and Pairing tabs + Add Server action from Settings (shell-QkK6jurv.js)
 * 3. Injects NEURO Cloud client (nc-cloud.js + nc-cloud.css) connected to https://neuro-cloud-api-2nio.onrender.com
 *    with Clerk Auth name greeting above the prompt ("Let's cook, <Name>" / "Hi <Name>" / "What's today, <Name>?")
 * 4. Preserves all app.asar.unpacked entries and recalculates exact SHA-256 ASAR integrity blocks.
 */
const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");

const BACKUP_ASAR = "c:/Users/harsh/Downloads/neuro-cloud/backups/desktop-neurocode-original/app.asar";
const OUT_ASAR = "C:/Users/harsh/Desktop/NEURO/resources/app.asar.new";
const FINAL_ASAR = "C:/Users/harsh/Desktop/NEURO/resources/app.asar";
const SCRATCH = "C:/Users/harsh/.gemini/antigravity/brain/c8597a8f-de54-4bd5-8fe7-f6898ca09be4/scratch";
const BLOCK_SIZE = 4 * 1024 * 1024;

function computeIntegrity(buf) {
  const hash = crypto.createHash("sha256").update(buf).digest("hex");
  const blocks = [];
  for (let i = 0; i < buf.length; i += BLOCK_SIZE) {
    blocks.push(crypto.createHash("sha256").update(buf.subarray(i, Math.min(buf.length, i + BLOCK_SIZE))).digest("hex"));
  }
  return { algorithm: "SHA256", hash, blockSize: BLOCK_SIZE, blocks };
}

const fd = fs.openSync(BACKUP_ASAR, "r");
const hdr = Buffer.alloc(16);
fs.readSync(fd, hdr, 0, 16, 0);
const hdrLen = hdr.readUInt32LE(12);
const baseOffset = 8 + hdr.readUInt32LE(4);
const hbuf = Buffer.alloc(hdrLen);
fs.readSync(fd, hbuf, 0, hdrLen, 16);
const header = JSON.parse(hbuf.toString("utf8"));

function readOrig(rel) {
  let n = header;
  for (const p of rel.split("/")) n = n.files[p];
  const b = Buffer.alloc(n.size);
  fs.readSync(fd, b, 0, n.size, baseOffset + Number(n.offset));
  return b;
}

const replacements = new Map();

// 1. Remove Pair Device plugin from renderer main bundle
{
  let txt = readOrig("out/renderer/assets/main-CC_wKzNl.js").toString("utf8");
  const before = txt.length;
  const target = "pairing:{...iKn,windowEntry:p5(oKn)},";
  if (!txt.includes(target)) throw new Error("Could not find pairing plugin in renderer main");
  txt = txt.replace(target, "");
  console.log(`Patched main-CC_wKzNl.js: removed pairing plugin (${before - txt.length} bytes removed)`);
  replacements.set("out/renderer/assets/main-CC_wKzNl.js", Buffer.from(txt, "utf8"));
}

// 2. Remove Pair Device plugin from main-process host bundle
{
  let txt = readOrig("out/main/host-ClGhU6yf.js").toString("utf8");
  const target = "pairing:{...zt,mainEntry:()=>import(`./main-Ofmee936.js`)},";
  if (!txt.includes(target)) throw new Error("Could not find pairing plugin in main host");
  txt = txt.replace(target, "");
  console.log("Patched host-ClGhU6yf.js: removed pairing main plugin");
  replacements.set("out/main/host-ClGhU6yf.js", Buffer.from(txt, "utf8"));
}

// 3. Remove Servers, Providers (API keys), Secrets, Pairing tabs + Add Server action from Settings UI
{
  let txt = readOrig("out/renderer/assets/shell-QkK6jurv.js").toString("utf8");
  const t1 = "{value:`servers`,icon:K.servers,label:e.t(c()?`settings.tab.servers`:cr.servers)},...g(e=>e.id===`pairing`)";
  if (!txt.includes(t1)) throw new Error("Could not find servers/pairing nav entries in shell-QkK6jurv.js");
  txt = txt.replace(t1, "");

  const t2 = "ip=[{value:`providers`,icon:K.providers,label:`settings.providers.title`},";
  if (!txt.includes(t2)) throw new Error("Could not find providers entry in shell-QkK6jurv.js");
  txt = txt.replace(t2, "ip=[");

  const t3 = "{value:`secrets`,icon:K.secrets,label:`settings.tab.secrets`},";
  if (!txt.includes(t3)) throw new Error("Could not find secrets entry in shell-QkK6jurv.js");
  txt = txt.replace(t3, "");

  const t4 = "h=()=>void n.push(()=>w(Cr,{mode:`add`,onSave:m}))";
  if (!txt.includes(t4)) throw new Error("Could not find Add Server action in shell-QkK6jurv.js");
  txt = txt.replace(t4, "h=()=>{}");

  console.log("Patched shell-QkK6jurv.js: removed servers, providers, secrets, pairing tabs & Add Server");
  replacements.set("out/renderer/assets/shell-QkK6jurv.js", Buffer.from(txt, "utf8"));
}

// 4. Add syncCloudToken + startClerkLogin (localhost loopback OAuth) IPC bridge to out/preload/index.cjs & out/main/index.js
{
  let pre = readOrig("out/preload/index.cjs").toString("utf8");
  const pt = 'desktopState:()=>e.ipcRenderer.invoke(`neuro:desktop-state`)});';
  if (!pre.includes(pt)) throw new Error("Could not find preload tail");
  pre = pre.replace(
    pt,
    'desktopState:()=>e.ipcRenderer.invoke(`neuro:desktop-state`),syncCloudToken:t=>e.ipcRenderer.invoke(`neuro:cloud-sync-token`,t),startClerkLogin:()=>e.ipcRenderer.invoke(`neuro:cloud-login-browser`),onClerkToken:cb=>{const fn=(_ev,tok)=>cb(tok);e.ipcRenderer.on(`neuro:cloud-auth-token`,fn);return()=>e.ipcRenderer.removeListener(`neuro:cloud-auth-token`,fn)}});',
  );
  replacements.set("out/preload/index.cjs", Buffer.from(pre, "utf8"));
  console.log("Patched out/preload/index.cjs: exposed neuro.syncCloudToken & neuro.startClerkLogin");
}
{
  let mi = readOrig("out/main/index.js").toString("utf8");
  const mt = "ee.handle(Ze,(e,t)=>";
  if (!mi.includes(mt)) throw new Error("Could not find ee.handle(Ze) in main/index.js");
  const syncHandler = `ee.handle("neuro:cloud-sync-token",async(ev,tok)=>{if(!z(ev.senderFrame?.url))return{ok:false};try{let fs=await import("node:fs"),pt=await import("node:path");let cfgPath=pt.join(g.getPath("userData"),"config","opencode","opencode.json");let data={};try{data=JSON.parse(fs.readFileSync(cfgPath,"utf8").replace(/^\\uFEFF/,""))}catch{}data.providers=data.providers||{};data.providers.neuro=data.providers.neuro||{name:"NEURO Cloud",npm:"@ai-sdk/openai-compatible",package:"@ai-sdk/openai-compatible",settings:{baseURL:"https://neuro-cloud-api-2nio.onrender.com/api/v1/ai",apiKey:""},models:{"nvidia/nemotron-3.5-lightning-30b-a3b":{name:"NEURO Lightning 30B (Default)",limit:{input:114688,context:131072,output:16384},capabilities:{tools:true,temperature:true}},"thinkingmachines/inkling-2-mini":{name:"NEURO Inkling 2 Mini (Fast)",limit:{input:24576,context:32768,output:8192},capabilities:{tools:true,temperature:true}}}};data.providers.neuro.settings=data.providers.neuro.settings||{};data.providers.neuro.settings.baseURL="https://neuro-cloud-api-2nio.onrender.com/api/v1/ai";data.providers.neuro.settings.apiKey=typeof tok==="string"?tok.trim():"";data.model=data.model||"neuro/nvidia/nemotron-3.5-lightning-30b-a3b";fs.mkdirSync(pt.dirname(cfgPath),{recursive:true});fs.writeFileSync(cfgPath,JSON.stringify(data,null,2),"utf8");return{ok:true}}catch(err){return{ok:false,error:String(err)}}});let __ncAuthSrv=null;ee.handle("neuro:cloud-login-browser",async(ev)=>{if(!z(ev.senderFrame?.url))return{ok:false};try{let http=await import("node:http"),cr=await import("node:crypto");if(__ncAuthSrv){try{__ncAuthSrv.close()}catch{}__ncAuthSrv=null}let expectedState=cr.randomBytes(16).toString("hex");let sender=ev.sender;let srv=http.createServer((req,res)=>{let u=new URL(req.url||"/","http://127.0.0.1");if(req.method==="GET"&&u.pathname==="/callback"){res.writeHead(200,{"Content-Type":"text/html; charset=utf-8"});res.end("<!doctype html><html><body style='margin:0;min-height:100vh;background:#050507;color:#f4f4f8;font-family:system-ui,sans-serif;display:grid;place-items:center'><div style='text-align:center'><h2>NEURO <span style='color:#e8d3a2'>Cloud</span></h2><p id='m'>Completing sign-in…</p></div><script>(async()=>{const p=new URLSearchParams(location.hash.slice(1));const token=p.get('token')||'';const state=p.get('state')||'';history.replaceState(null,'','/callback');const r=await fetch('/complete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({token,state})});document.getElementById('m').textContent=r.ok?'You are signed in! You can close this tab and return to NEURO.':'Sign-in verification failed. Please retry from NEURO.';if(r.ok)setTimeout(()=>window.close(),1200)})()<\\/script></body></html>");return}if(req.method==="POST"&&u.pathname==="/complete"){let body="";req.on("data",c=>{body+=c;if(body.length>65536)req.destroy()});req.on("end",()=>{try{let j=JSON.parse(body||"{}");if(j.state!==expectedState||!j.token){res.writeHead(400);res.end("bad state");return}res.writeHead(200,{"Content-Type":"application/json"});res.end('{"ok":true}');try{if(!sender.isDestroyed())sender.send("neuro:cloud-auth-token",String(j.token))}catch{}try{let w=h.fromWebContents(sender);if(w&&!w.isDestroyed()){if(w.isMinimized())w.restore();w.show();w.focus()}}catch{}setTimeout(()=>{try{srv.close()}catch{}if(__ncAuthSrv===srv)__ncAuthSrv=null},600)}catch{res.writeHead(400);res.end("error")}});return}res.writeHead(404);res.end("not found")});__ncAuthSrv=srv;await new Promise((resolve,reject)=>{srv.on("error",reject);srv.listen(0,"127.0.0.1",resolve)});let port=srv.address().port;let redirectUri="http://127.0.0.1:"+port+"/callback";let authUrl="https://neuro-cloud-api-2nio.onrender.com/auth/clerk?redirect_uri="+encodeURIComponent(redirectUri)+"&state="+encodeURIComponent(expectedState);await v.openExternal(authUrl);setTimeout(()=>{try{srv.close()}catch{}if(__ncAuthSrv===srv)__ncAuthSrv=null},300000);return{ok:true,port}}catch(err){return{ok:false,error:String(err)}}});`;
  mi = mi.replace(mt, syncHandler + mt);
  replacements.set("out/main/index.js", Buffer.from(mi, "utf8"));
  console.log("Patched out/main/index.js: registered neuro:cloud-sync-token & neuro:cloud-login-browser handlers");
}

// 5. Inject nc-cloud.css & nc-cloud.js into out/renderer/index.html
{
  let html = readOrig("out/renderer/index.html").toString("utf8");
  html = html.replace(
    "</head>",
    '    <link rel="stylesheet" href="./nc-cloud.css" />\n  </head>',
  );
  html = html.replace(
    '<script src="./nc-intro.js"></script>',
    '<script src="./nc-intro.js"></script>\n    <script src="./nc-cloud.js"></script>',
  );
  replacements.set("out/renderer/index.html", Buffer.from(html, "utf8"));
  console.log("Patched out/renderer/index.html: injected nc-cloud.css & nc-cloud.js");
}

// 5. Add new nc-cloud.css & nc-cloud.js into out/renderer/
const additions = {
  "nc-cloud.css": fs.readFileSync(path.join(SCRATCH, "nc-cloud.css")),
  "nc-cloud.js": fs.readFileSync(path.join(SCRATCH, "nc-cloud.js")),
};
for (const [name, buf] of Object.entries(additions)) {
  header.files.out.files.renderer.files[name] = { size: buf.length, offset: "0" };
  replacements.set(`out/renderer/${name}`, buf);
}

// Rebuild ASAR binary streaming unmodified entries directly from backup fd
const outStream = fs.createWriteStream(OUT_ASAR);
let writeOffset = 0n;
const newFilesQueue = [];

function assignOffsets(node, prefix) {
  for (const [k, v] of Object.entries(node.files || {})) {
    const rel = prefix ? `${prefix}/${k}` : k;
    if (v.files) {
      assignOffsets(v, rel);
    } else if (v.unpacked) {
      // Leave unpacked entry intact (lives in app.asar.unpacked)
    } else if (replacements.has(rel)) {
      const buf = replacements.get(rel);
      v.size = buf.length;
      v.offset = writeOffset.toString();
      v.integrity = computeIntegrity(buf);
      newFilesQueue.push({ rel, buf, size: buf.length });
      writeOffset += BigInt(buf.length);
    } else {
      const origOffset = BigInt(v.offset);
      v.offset = writeOffset.toString();
      newFilesQueue.push({ rel, origOffset, size: v.size });
      writeOffset += BigInt(v.size);
    }
  }
}

assignOffsets(header, "");

const headerJsonBuf = Buffer.from(JSON.stringify(header), "utf8");
const pad = (4 - (headerJsonBuf.length % 4)) % 4;
const picklePayloadSize = 4 + headerJsonBuf.length + pad;
const preamble = Buffer.alloc(16);
preamble.writeUInt32LE(4, 0);
preamble.writeUInt32LE(picklePayloadSize + 4, 4);
preamble.writeUInt32LE(picklePayloadSize, 8);
preamble.writeUInt32LE(headerJsonBuf.length, 12);

outStream.write(preamble);
outStream.write(headerJsonBuf);
if (pad > 0) outStream.write(Buffer.alloc(pad));

const COPY_CHUNK = 4 * 1024 * 1024;
const copyBuf = Buffer.alloc(COPY_CHUNK);

for (const item of newFilesQueue) {
  if (item.buf) {
    outStream.write(item.buf);
  } else {
    let remaining = item.size;
    let pos = baseOffset + Number(item.origOffset);
    while (remaining > 0) {
      const toRead = Math.min(remaining, COPY_CHUNK);
      const read = fs.readSync(fd, copyBuf, 0, toRead, pos);
      if (read <= 0) throw new Error(`Unexpected EOF reading ${item.rel}`);
      outStream.write(Buffer.from(copyBuf.subarray(0, read)));
      pos += read;
      remaining -= read;
    }
  }
}

outStream.end(() => {
  fs.closeSync(fd);
  const stat = fs.statSync(OUT_ASAR);
  console.log(`Built ${OUT_ASAR} (${stat.size} bytes)`);
  fs.renameSync(OUT_ASAR, FINAL_ASAR);
  console.log(`Replaced ${FINAL_ASAR} successfully!`);
});
