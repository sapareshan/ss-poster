"""Builds tagger.html: a grid of the album where YOU tag who is in each photo (site people only)."""
import json, re, requests
from pathlib import Path
from bs4 import BeautifulSoup
HERE = Path(__file__).parent.parent
url = (HERE / "album_url.txt").read_text().strip()
html = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=60).text
seen, photos = set(), []
for u, w, h in re.findall(r'\["(https://lh3\.googleusercontent\.com/pw/[^"]+)",(\d+),(\d+)', html):
    pid = u.rsplit("/", 1)[-1][-32:]
    if pid not in seen:
        seen.add(pid)
        photos.append({"id": pid, "url": u, "w": int(w), "h": int(h)})
feed = BeautifulSoup(requests.get("https://ss2026.dsignzmedia.com/index.php", timeout=30).text, "html.parser")
names = [re.sub(r"\s*\(\d+\)$", "", o.get_text(strip=True)) for o in feed.select("form.person-filter option") if o.get("value")]
page = r'''<!doctype html><meta charset=utf-8><title>Album tagger</title>
<style>
body{margin:0;background:#111;color:#eee;font:15px system-ui}
header{position:sticky;top:0;background:#000;padding:10px 14px;display:flex;gap:10px;align-items:center;z-index:5;flex-wrap:wrap}
button,select{background:#2a2a2a;color:#eee;border:1px solid #444;border-radius:6px;padding:6px 12px;cursor:pointer}
#grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:4px;padding:4px}
.c{position:relative;aspect-ratio:1;background:#222;cursor:pointer}.c img{width:100%;height:100%;object-fit:cover}
.c b{position:absolute;left:0;right:0;bottom:0;background:rgba(0,0,0,.75);font-size:12px;padding:2px 4px;color:#7CFC8A}
.c.skip{opacity:.35}
#ov{position:fixed;inset:0;background:rgba(0,0,0,.94);display:none;z-index:9;grid-template-columns:1fr 280px}
#ov.on{display:grid}#big{max-width:100%;max-height:100vh;margin:auto;display:block;object-fit:contain;width:100%;height:100vh}
#side{padding:12px;overflow:auto;background:#0b0b0b}
.chip{display:block;width:100%;margin:3px 0;text-align:left}.chip.on{background:#1f7a3a;border-color:#2fbf5a}
</style>
<header><b>Tag who is in each photo</b><span id=cnt></span>
<select id=f><option value=all>All</option><option value=un>Untagged</option><option value=tag>Tagged</option></select>
<button id=exp>Export tags</button><button id=imp>Import</button><span style="opacity:.6">Click a photo → pick the person (site people only). "Skip" = not usable. ←/→ next, Esc close.</span></header>
<div id=grid></div>
<div id=ov><div><img id=big></div><div id=side></div></div>
<script>
const D=__DATA__; let T=JSON.parse(localStorage.tags||'{}'), S=JSON.parse(localStorage.skip||'[]'), cur=0, list=[];
const g=document.getElementById('grid'),ov=document.getElementById('ov');
function save(){localStorage.tags=JSON.stringify(T);localStorage.skip=JSON.stringify(S);}
function render(){
  const f=document.getElementById('f').value; g.innerHTML=''; list=D.photos.filter(p=>f=='all'||(f=='un'&&!T[p.id]?.length&&!S.includes(p.id))||(f=='tag'&&T[p.id]?.length));
  list.forEach((p,i)=>{const d=document.createElement('div');d.className='c'+(S.includes(p.id)?' skip':'');
    d.innerHTML=`<img loading=lazy src="${p.url}=w300-h300-c">`+(T[p.id]?.length?`<b>${T[p.id].join(', ')}</b>`:'');d.onclick=()=>open(i);g.appendChild(d);});
  document.getElementById('cnt').textContent=` ${Object.values(T).filter(a=>a.length).length} tagged / ${D.photos.length}`;
}
function open(i){cur=i;const p=list[i];document.getElementById('big').src=p.url+'=w1100';
  const s=document.getElementById('side');s.innerHTML=`<p>${i+1}/${list.length}</p>`;
  D.names.forEach(n=>{const b=document.createElement('button');b.className='chip'+((T[p.id]||[]).includes(n)?' on':'');b.textContent=n;
    b.onclick=()=>{T[p.id]=T[p.id]||[];const k=T[p.id].indexOf(n);k<0?T[p.id].push(n):T[p.id].splice(k,1);S=S.filter(x=>x!=p.id);save();open(cur);};s.appendChild(b);});
  const sk=document.createElement('button');sk.className='chip';sk.textContent='Skip (nobody from the site / unusable)';sk.onclick=()=>{if(!S.includes(p.id))S.push(p.id);delete T[p.id];save();next(1);};s.appendChild(sk);
  ov.classList.add('on');}
function next(d){cur=Math.min(Math.max(cur+d,0),list.length-1);open(cur);}
document.onkeydown=e=>{if(!ov.classList.contains('on'))return;if(e.key=='Escape'){ov.classList.remove('on');render();}if(e.key=='ArrowRight')next(1);if(e.key=='ArrowLeft')next(-1);};
document.getElementById('f').onchange=render;
document.getElementById('exp').onclick=()=>{const t=JSON.stringify({tags:Object.fromEntries(Object.entries(T).filter(([k,v])=>v.length)),skip:S},null,1);
  navigator.clipboard?.writeText(t);const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([t],{type:'application/json'}));a.download='album_tags.json';a.click();};
document.getElementById('imp').onclick=()=>{const t=prompt('Paste exported JSON');if(!t)return;const j=JSON.parse(t);T=j.tags||{};S=j.skip||[];save();render();};
render();
</script>'''
(HERE / "tagger.html").write_text(page.replace("__DATA__", json.dumps({"photos": photos, "names": names}, ensure_ascii=False)), encoding="utf-8")
print(len(photos), "photos;", len(names), "site people:", names)
