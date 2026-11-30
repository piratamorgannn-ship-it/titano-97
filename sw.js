// Titano '99 — prima la rete (senza cache HTTP), poi la cache per giocare offline
const CACHE='titano97-1.1.2';
const FILES=['./','index.html','manifest.webmanifest','icon-192.png','icon-512.png','icon-maskable-192.png','icon-maskable-512.png','apple-touch-icon.png','luke.png','simon.png','mike.png','g.png','cover.jpg','music/blockhead.mp3','music/blockhead-strada.mp3','data/meta.json','data/t.bin.gz','data/h.bin.gz','data/s.bin.gz','data/z.bin.gz','data/roads.json.gz','vendor/fflate.js'];
self.addEventListener('install',e=>{e.waitUntil(caches.open(CACHE).then(c=>Promise.all(FILES.map(f=>fetch(f,{cache:'no-cache'}).then(r=>r.ok&&c.put(f,r)).catch(()=>{})))));self.skipWaiting();});
self.addEventListener('activate',e=>{e.waitUntil(caches.keys().then(k=>Promise.all(k.filter(x=>x!==CACHE).map(x=>caches.delete(x)))).then(()=>self.clients.claim()));});
self.addEventListener('fetch',e=>{const r=e.request;if(r.method!=='GET'||r.headers.has('range'))return;const same=new URL(r.url).origin===location.origin;
 e.respondWith((same?fetch(r.url,{cache:'no-cache'}):fetch(r)).then(res=>{if(res.ok&&same){const c=res.clone();caches.open(CACHE).then(x=>x.put(r.url.split('?')[0],c));}return res;}).catch(()=>caches.match(r.url.split('?')[0]).then(m=>m||caches.match(r,{ignoreSearch:true}))));});
