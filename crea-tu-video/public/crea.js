// Motor de "Crea tu video". Todo se dibuja en un canvas a partir del tiempo t, así se puede reproducir, saltar y exportar igual.
const W=720,H=1280,cv=$('cv'),x=cv.getContext('2d');let AC,P=null,fuente=null,t0=0,pos=0,cuadro=0,grabando=false;
const quieto=matchMedia('(prefers-reduced-motion:reduce)').matches;
const lim=(a,b,c)=>Math.min(c,Math.max(b,a)),mez=(a,b,k)=>a+(b-a)*k,sal=k=>1-Math.pow(1-lim(k,0,1),4),reb=k=>{k=lim(k,0,1);return 1+2.7*Math.pow(k-1,3)+1.7*Math.pow(k-1,2)};
const audio=()=>AC||(AC=new (window.AudioContext||webkitAudioContext)({sampleRate:44100}));
const bin=b=>Uint8Array.from(atob(b),c=>c.charCodeAt(0));

// 1. Color: agrupa los píxeles de la foto (k-medias en espacio OKLab) y elige acento, oscuro y claro
const aLab=(r,g,b)=>{[r,g,b]=[r,g,b].map(v=>(v/=255)<=.04045?v/12.92:((v+.055)/1.055)**2.4);const l=Math.cbrt(.4122*r+.5363*g+.0515*b),m=Math.cbrt(.2119*r+.6807*g+.1074*b),s=Math.cbrt(.0883*r+.2817*g+.63*b);return[.2105*l+.7936*m-.0041*s,1.978*l-2.4286*m+.4506*s,.0259*l+.7828*m-.8087*s]};
const css=(L,a,b)=>`oklab(${L.toFixed(3)} ${a.toFixed(3)} ${b.toFixed(3)})`;
function paleta(im){const c=document.createElement('canvas');c.width=c.height=48;const q=c.getContext('2d',{willReadFrequently:true});q.drawImage(im,0,0,48,48);const d=q.getImageData(0,0,48,48).data,px=[];for(let i=0;i<d.length;i+=4)px.push(aLab(d[i],d[i+1],d[i+2]));
px.sort((a,b)=>a[0]-b[0]);let C=[.05,.25,.5,.75,.95].map(k=>[...px[Math.floor(k*(px.length-1))]]),N;
for(let v=0;v<12;v++){const S=C.map(()=>[0,0,0,0]);for(const p of px){let m=9,j=0;C.forEach((k,i)=>{const e=(p[0]-k[0])**2+(p[1]-k[1])**2*2+(p[2]-k[2])**2*2;if(e<m){m=e;j=i}});S[j][0]+=p[0];S[j][1]+=p[1];S[j][2]+=p[2];S[j][3]++}N=S.map(s=>s[3]/px.length);C=S.map((s,i)=>s[3]?s.slice(0,3).map(z=>z/s[3]):C[i])}
const cr=c=>Math.hypot(c[1],c[2]),ord=C.map((c,i)=>({c,n:N[i]})).sort((a,b)=>cr(b.c)*Math.sqrt(b.n+.04)-cr(a.c)*Math.sqrt(a.n+.04)),k=ord[0].c,u=cr(k)<.025?[.78,.03,.12]:k,f=Math.min(2.2,Math.max(1,.13/Math.max(cr(u),.01)));
return{ac:css(.79,u[1]*f,u[2]*f),os:css(.17,u[1]*.35,u[2]*.35),cl:css(.96,u[1]*.14,u[2]*.14),muestra:C.map((c,i)=>[css(...c),N[i]]).sort((a,b)=>b[1]-a[1])}}

// Foco: busca dónde está el detalle de la foto para que ningún recorte pierda el producto
function foco(im){const n=64,c=document.createElement('canvas');c.width=c.height=n;const q=c.getContext('2d',{willReadFrequently:true});q.drawImage(im,0,0,n,n);const d=q.getImageData(0,0,n,n).data,L=i=>d[i]*.3+d[i+1]*.59+d[i+2]*.11,e=[];let m=0;for(let y=1;y<n-1;y++)for(let X=1;X<n-1;X++){const i=(y*n+X)*4,g=Math.abs(L(i+4)-L(i-4))+Math.abs(L(i+n*4)-L(i-n*4));e.push([X/n,y/n,g]);m=Math.max(m,g)}const f=e.filter(z=>z[2]>m*.22);let a=0,b=0,w=0;f.forEach(z=>{a+=z[0]*z[2];b+=z[1]*z[2];w+=z[2]});a/=w;b/=w;let v=0;f.forEach(z=>v+=((z[0]-a)**2+(z[1]-b)**2)*z[2]);return{x:a,y:b,r:lim(Math.sqrt(v/w)*2.1,.3,.62)}}

// 2. Voz: mide el volumen y recorta el silencio de los bordes
function recorta(b){const d=b.getChannelData(0),n=441;let i=0,j=d.length-n;const e=k=>{let s=0;for(let z=k;z<k+n;z++)s+=d[z]*d[z];return Math.sqrt(s/n)};while(i<j&&e(i)<.012)i+=n;while(j>i&&e(j)<.012)j-=n;return{b,de:Math.max(0,i/b.sampleRate-.03),du:Math.min(b.duration,(j+n)/b.sampleRate+.06)-Math.max(0,i/b.sampleRate-.03)}}

// 3. Pulso: prueba los tempos de 84 a 124 y se queda con el que deja menos espera entre la voz y el próximo golpe
function pulso(ds){let m={e:99};for(let bpm=84;bpm<=124;bpm++){const g=60/bpm;let t=0,e=0;const ini=[];ds.forEach((d,i)=>{ini.push(t);const fin=t+d+(i===ds.length-1?1.1:.12),s=Math.ceil(fin/g-1e-6)*g;e+=s-fin;t=s});if(e<m.e)m={e,bpm,ini,tot:t}}return m}

// 4. Música: batería, bajo y acordes escritos nota por nota. Baja sola cuando entra la voz
async function mezcla(p){const sr=44100,o=new OfflineAudioContext(2,Math.ceil(p.tot*sr),sr),g=60/p.bpm,mus=o.createGain(),com=o.createDynamicsCompressor();com.connect(o.destination);mus.connect(com);
const ru=o.createBuffer(1,sr,sr),rd=ru.getChannelData(0);let se=7;for(let i=0;i<sr;i++){se=(se*16807)%2147483647;rd[i]=se/1073741823-1}
const nota=(f,t,d,v,tp,co)=>{const a=o.createOscillator(),e=o.createGain(),l=o.createBiquadFilter();a.type=tp;a.frequency.value=f;l.frequency.value=co;e.gain.setValueAtTime(0,t);e.gain.linearRampToValueAtTime(v,t+.02);e.gain.exponentialRampToValueAtTime(.0008,t+d);a.connect(l).connect(e).connect(mus);a.start(t);a.stop(t+d+.02)};
const T={cercano:[[0,4,7,11],[9,12,16,19],[5,9,12,16],[7,11,14,17]],elegante:[[0,3,7,10],[8,12,15,19],[3,7,10,14],[10,14,17,20]],divertido:[[0,4,7,9],[5,9,12,14],[2,5,9,12],[7,11,14,16]]}[p.tono]||[[0,4,7,11]],raiz=p.tono==='elegante'?110:130.81,st=n=>raiz*2**(n/12);
const n=Math.round(p.tot/g);for(let b=0;b<n;b++){const t=b*g,ac=T[(b>>2)%T.length],fin=b>=n-2;
if(!fin&&(b%2===0||p.tono==='divertido')){const a=o.createOscillator(),e=o.createGain();a.frequency.setValueAtTime(130,t);a.frequency.exponentialRampToValueAtTime(44,t+.11);e.gain.setValueAtTime(.62,t);e.gain.exponentialRampToValueAtTime(.001,t+.24);a.connect(e).connect(mus);a.start(t);a.stop(t+.26)}
if(!fin)for(const k of[.5,...(b%4===3?[.75]:[])]){const s=o.createBufferSource(),e=o.createGain(),l=o.createBiquadFilter();s.buffer=ru;l.type='highpass';l.frequency.value=7600;e.gain.setValueAtTime(.075,t+k*g);e.gain.exponentialRampToValueAtTime(.001,t+k*g+.06);s.connect(l).connect(e).connect(mus);s.start(t+k*g,b%7*.1,.07)}
if(b%4===0)ac.forEach((z,i)=>nota(st(z),t+i*.018,g*3.9,.085,'triangle',1500));nota(st(ac[0])/2,t,g*(b%2?.45:.85),.2,'sine',420);if(b%2)nota(st(ac[1+(b>>1)%3])*2,t+g/2,g*.8,.035,'triangle',3200)}
mus.gain.setValueAtTime(.95,0);p.es.forEach(s=>{if(!s.v)return;const a=s.ini+.04;mus.gain.setTargetAtTime(.34,Math.max(0,a-.06),.05);mus.gain.setTargetAtTime(.95,a+s.v.du,.12);const z=o.createBufferSource(),e=o.createGain();z.buffer=s.v.b;e.gain.value=1.15;z.connect(e).connect(com);z.start(a,s.v.de,s.v.du)});
mus.gain.setTargetAtTime(0,p.tot-.7,.22);return o.startRendering()}

// 5. Subtítulos: reparte el tiempo de la voz según el largo de cada palabra
function palabras(s){const w=s.voz.split(' '),pe=w.map(z=>z.length+2+(/[,.?]$/.test(z)?4:0)),su=pe.reduce((a,b)=>a+b,0),d=s.v?s.v.du:s.dur-.3;let t=.04;return w.map((z,i)=>{const r={z,t,f:t+pe[i]/su*d};t=r.f;return r})}

async function arma(g){const ims=await Promise.all(g.fotos.map(async u=>{const i=new Image();i.src=u;await i.decode();return i})),vo=await Promise.all(g.voces.map(async v=>recorta(await audio().decodeAudioData(v))));
const pu=pulso(vo.map(v=>v.du)),es=g.escenas.map((s,i)=>({...s,v:vo[i],ini:pu.ini[i],dur:(pu.ini[i+1]??pu.tot)-pu.ini[i]}));es.forEach(s=>s.pa=palabras(s));
const p={...g,...pu,es,im:ims,pal:paleta(ims[0])};p.fo=ims.map(foco);p.mez=await mezcla(p);return p}

// Dibujo
const fu=(t,p=800)=>`${p} ${t}px Bricolage, system-ui, sans-serif`;
function tapa(im,z=1,dx=0,dy=0,X=0,Y=0,w=W,h=H){const e=Math.max(w/im.width,h/im.height)*z,iw=im.width*e,ih=im.height*e;x.drawImage(im,X+(w-iw)/2+dx*(iw-w)/2,Y+(h-ih)/2+dy*(ih-h)/2,iw,ih)}
// Recorte centrado en el objeto
function cerca(n,X,Y,w,h,z=1){const im=P.im[n],f=P.fo[n],e=Math.max(w,h)/(2*f.r*Math.min(im.width,im.height))*z,k=Math.max(e,w/im.width,h/im.height),iw=im.width*k,ih=im.height*k;x.drawImage(im,lim(X+w/2-f.x*iw,X+w-iw,X),lim(Y+h/2-f.y*ih,Y+h-ih,Y),iw,ih)}
const caja=(X,Y,w,h,r)=>{x.beginPath();x.roundRect(X,Y,w,h,r)};
function lineas(ps,an,t){x.font=fu(t);const L=[[]];let w=0;const e=x.measureText(' ').width;for(const p of ps){const m=x.measureText(p.z).width;if(w&&w+m>an){L.push([]);w=0}L.at(-1).push({...p,x:w,m});w+=m+e}return L}
function ajusta(ps,an,al,max,min=40){for(let t=max;t>=min;t-=4){const L=lineas(ps,an,t);if(L.length*t*1.02<=al&&L.every(l=>l.at(-1).x+l.at(-1).m<=an))return{L,t}}return{L:lineas(ps,an,min),t:min}}
function bloque(ps,X,Y,an,al,max,k,{col='#fff',ac=P.pal.ac,cen=false,abajo=false,pas=false}={}){const{L,t}=ajusta(ps,an,al,max),hh=t*1.02;let y=abajo?Y-L.length*hh:Y;x.textBaseline='alphabetic';x.textAlign='left';L.forEach(l=>{const tw=l.at(-1).x+l.at(-1).m,ox=cen?X+(an-tw)/2:X;l.forEach(p=>{const q=(k-p.t+.07)/.22;if(q<=0)return;const e=quieto?1:reb(q);x.save();x.translate(ox+p.x+p.m/2,y+t*.82);x.scale(.7+.3*e,.7+.3*e);x.globalAlpha*=lim(q*2.5,0,1);if(pas&&p.k){x.fillStyle=P.pal.os;caja(-p.m/2-t*.14,-t*.84,p.m+t*.28,t*1.1,t*.18);x.fill()}x.fillStyle=(p.k||(p.f&&k>=p.t&&k<p.f))?ac:col;x.font=fu(t);x.textAlign='center';x.fillText(p.z,0,0);x.restore()});y+=hh});return y}
const marca=(s,t=.12,d=.1)=>{let i=0;const o=[];s.split(/(\*[^*]+\*)/).forEach(b=>{const k=b[0]==='*';b.replace(/\*/g,'').trim().split(/\s+/).filter(Boolean).forEach(z=>o.push({z,k,t:t+d*i++}))});return o};
function subt(s,k,y=1130){const i=s.pa.findIndex(p=>k<p.f+.05);const j=i<0?s.pa.length-1:i,g=Math.floor(j/4)*4,l=s.pa.slice(g,g+4),tx=l.map(p=>p.z).join(' ');x.font=fu(40,700);const e=x.measureText(' ').width,w=x.measureText(tx).width;x.fillStyle='rgba(10,9,12,.82)';caja(W/2-w/2-26,y-48,w+52,72,18);x.fill();let X=W/2-w/2;x.textAlign='left';l.forEach(p=>{x.fillStyle=k>=p.t&&k<p.f?P.pal.ac:'#fff';x.fillText(p.z,X,y);X+=x.measureText(p.z).width+e})}
function velo(a,b,c0,c1){const g=x.createLinearGradient(0,a,0,b);g.addColorStop(0,c0);g.addColorStop(1,c1);x.fillStyle=g;x.fillRect(0,Math.min(a,b),W,Math.abs(b-a))}
const golpe=t=>{const g=60/P.bpm,f=(t%g)/g;return quieto?0:Math.exp(-f*7)};

const ESC=[
(s,k,t)=>{const q=sal(k/1.1);tapa(P.im[0],mez(1.5,1.12,q)-k*.012+golpe(t)*.008,0,mez(.5,-.1,q));velo(480,H,'rgba(0,0,0,0)','rgba(0,0,0,.9)');bloque(s.pa,48,1200,W-96,560,112,k,{abajo:true})},
(s,k,t)=>{x.save();x.filter='grayscale(1) contrast(1.05) brightness(.42)';const z=quieto?0:1;tapa(P.im[1],1.25+k*.03,Math.sin(t*2.3)*.12*z,Math.cos(t*1.7)*.1*z);x.restore();const m=marca(s.texto);bloque(m,48,400,W-96,470,150,k,{ac:'#fff'});const kk=m.find(p=>p.k)||m.at(-1),q=sal((k-kk.t-.35)/.4);if(q>0){const{L,t:ta}=ajusta(m,W-96,470,150);L.forEach((l,i)=>l.forEach(p=>{if(p.z!==kk.z)return;x.fillStyle=P.pal.ac;x.fillRect(48+p.x-10,400+i*ta*1.02+ta*.5,(p.m+20)*q,Math.max(10,ta*.09))}))}subt(s,k)},
(s,k,t)=>{x.fillStyle=P.pal.ac;x.fillRect(0,0,W,H);x.save();x.globalAlpha=.13;x.fillStyle=P.pal.os;x.font=fu(250);x.textAlign='left';const n=(P.producto+' ').toUpperCase(),w=x.measureText(n).width||1;for(let i=0;i<6;i++){const o=(t*90*(i%2?1:-1))%w;for(let X=-w+o;X<W+w;X+=w)x.fillText(n,X,210+i*232)}x.restore();const q=sal((k-.12)/.7),y=mez(H+40,470,q);x.save();caja(110,y,500,570,44);x.clip();cerca(0,110,y,500,570,1+k*.03);x.restore();bloque(marca(s.texto,.05),48,120,W-96,300,132,k,{col:P.pal.os,ac:P.pal.ac,cen:true,pas:true});subt(s,k)},
(s,k,t)=>{tapa(P.im[1],1.32-Math.min(.2,k*.05),mez(.7,-.7,lim(k/s.dur,0,1)),0);velo(820,H,'rgba(0,0,0,0)','rgba(0,0,0,.6)');const m=marca(s.texto,0,0),q=reb((k-.25)/.45);if(k>.25){x.save();x.translate(W/2,250);x.rotate(-.05);x.scale(q,q);const{L,t:ta}=ajusta(m,540,230,104),a=Math.max(...L.map(l=>l.at(-1).x+l.at(-1).m)),al=L.length*ta*1.02;x.fillStyle='#fff';caja(-a/2-40,-al/2-26,a+80,al+56,30);x.fill();x.textBaseline='alphabetic';L.forEach((l,i)=>l.forEach(p=>{const X=-(l.at(-1).x+l.at(-1).m)/2+p.x,Y=-al/2+i*ta*1.02+ta*.86;if(p.k){x.fillStyle=P.pal.ac;x.fillRect(X-6,Y-ta*.3,p.m+12,ta*.36)}x.fillStyle='#141216';x.font=fu(ta);x.textAlign='left';x.fillText(p.z,X,Y)}));x.restore()}subt(s,k)},
(s,k,t)=>{x.fillStyle=P.pal.os;x.fillRect(0,0,W,H);const q=sal(k/.8),r=mez(420,250,q);x.save();x.beginPath();x.arc(W/2,mez(640,390,q),r+golpe(t)*5,0,7);x.clip();cerca(0,W/2-r-6,mez(640,390,q)-r-6,2*r+12,2*r+12,1+k*.02);x.restore();bloque(P.producto.split(' ').map((z,i)=>({z,t:.35+i*.12})),48,700,W-96,240,120,k,{col:P.pal.cl,cen:true});const b=reb((k-.9)/.4);if(k>.9){x.save();x.translate(W/2,1010);const e=b*(1+golpe(t)*.03);x.scale(e,e);x.fillStyle=P.pal.ac;caja(-200,-46,400,92,46);x.fill();x.fillStyle=P.pal.os;x.font=fu(42);x.textAlign='center';x.fillText('Escríbenos',0,15);x.restore()}subt(s,k,1150)}];
function dibuja(t){if(!P)return;t=lim(t,0,P.tot-.001);let i=P.es.findIndex(s=>t<s.ini+s.dur);if(i<0)i=4;const s=P.es[i],k=t-s.ini;x.setTransform(1,0,0,1,0,0);x.globalAlpha=1;
if(k<.38&&i&&!quieto){const a=P.es[i-1];ESC[i-1](a,a.dur-.001,s.ini-.001);const q=sal(k/.38);x.save();x.beginPath();if(i===2)x.arc(W/2,H*.55,q*860,0,7);else if(i===3)x.rect(0,H*(1-q),W,H*q);else if(i===4)x.arc(W/2,640,q*860,0,7);else x.rect(W*(1-q),0,W*q,H);x.clip();ESC[i](s,k,t);x.restore()}else ESC[i](s,k,t);
x.font='600 20px Figtree, sans-serif';x.textAlign='center';x.fillStyle=i===2?P.pal.os:'#fff';x.globalAlpha=.75;x.fillText('Hecho con IA en el portafolio de Draybels Díaz',W/2,H-30);x.globalAlpha=1;return i}

// Reproductor
const tl=$('lt');let cl=[];
const fm=s=>'0:'+String(Math.floor(s)).padStart(2,'0');
function marcaT(t){const i=dibuja(t);cl.forEach((b,j)=>b.setAttribute('aria-pressed',j===i));const b=cl[i];if(b)$('ca').style.left=b.offsetLeft+b.offsetWidth*lim((t-P.es[i].ini)/P.es[i].dur,0,1)+'px';$('ti').textContent=fm(t)+' / '+fm(P.tot)}
const ahora=()=>fuente?AC.currentTime-t0:pos;
function pasa(){if(!fuente)return;const t=ahora();if(t>=P.tot){frena();pos=0;marcaT(P.tot-.01);return}marcaT(t);cuadro=requestAnimationFrame(pasa)}
function frena(){if(fuente){pos=ahora();fuente.onended=null;try{fuente.stop()}catch(e){}fuente=null}cancelAnimationFrame(cuadro);$('pl').classList.remove('on');$('pb').setAttribute('aria-label','Reproducir')}
async function toca(de=pos,a){if(!P)return;frena();const c=audio();await c.resume();if(de>=P.tot-.05)de=0;fuente=c.createBufferSource();fuente.buffer=P.mez;fuente.connect(c.destination);if(a)fuente.connect(a);t0=c.currentTime-de;fuente.start(0,de);$('pl').classList.add('on');$('pb').setAttribute('aria-label','Pausar');pasa()}
$('pb').onclick=()=>{if(!grabando)fuente?frena():toca()};
document.addEventListener('visibilitychange',()=>{if(document.hidden&&!grabando)frena()});

function muestra(p,fin){frena();P=p;pos=0;$('pl').hidden=false;cl.forEach(b=>b.remove());cl=p.es.map((s,i)=>{const b=document.createElement('button');b.type='button';b.className='clip';b.style.setProperty('--n',s.dur);b.textContent=['Gancho','Problema','Giro','Prueba','Cierre'][i];b.onclick=()=>{if(grabando)return;const v=!!fuente;frena();pos=s.ini+(v?0:Math.min(.9,s.dur*.6));v?toca(pos):marcaT(pos)};tl.insertBefore(b,$('ca'));return b});pos=0;marcaT(Math.min(1.6,p.es[0].dur*.75));
// Decisiones
const C=[['largo','Largo justo'],['tiempo','Se dice en 3 segundos'],['concreto','Lugar u hora'],['contigo','Te habla a ti'],['intriga','No nombra el producto']];
$('gan').replaceChildren(...p.ganchos.map((g,i)=>{const l=document.createElement('li');l.className=i?'':'gana';const a=document.createElement('p');a.textContent=g.t;const n=document.createElement('strong');n.textContent=g.n.total;const d=document.createElement('div');d.className='notas';C.forEach(([k,z])=>{const s=document.createElement('span');const mx={largo:25,tiempo:20,concreto:20,contigo:20,intriga:15}[k];s.className=g.n[k]>=mx*.7?'si':'';s.textContent=z;d.append(s)});l.append(n,a,d);return l}));
$('pal').replaceChildren(...p.pal.muestra.map(([c,n])=>{const s=document.createElement('i');s.style.cssText=`background:${c};flex:${Math.max(.08,n)}`;return s}),...[p.pal.ac].map(c=>{const s=document.createElement('i');s.className='el';s.style.background=c;return s}));
$('bpm').textContent=p.bpm+' golpes por minuto';$('esp').textContent=`Probé 41 tempos. Con este, los cinco cortes caen justo en un golpe y entre todos esperan solo ${p.e.toFixed(1).replace('.',',')} segundos.`;$('dec').hidden=false;if(fin)$('pl').scrollIntoView({behavior:quieto?'auto':'smooth',block:'center'})}

// Descarga: vuelve a tocar el video y lo graba en tu equipo
$('ba').onclick=async()=>{if(!P||grabando)return;if(!cv.captureStream||!window.MediaRecorder){$('av').textContent='Este navegador no deja grabar. Prueba en Chrome.';return}
const m=['video/mp4;codecs=avc1.42E01F,mp4a.40.2','video/mp4','video/webm;codecs=vp9,opus','video/webm'].find(z=>MediaRecorder.isTypeSupported(z)),d=audio().createMediaStreamDestination(),s=cv.captureStream(30);d.stream.getAudioTracks().forEach(z=>s.addTrack(z));const r=new MediaRecorder(s,{mimeType:m,videoBitsPerSecond:6e6}),b=[];r.ondataavailable=e=>e.data.size&&b.push(e.data);
grabando=true;$('ba').disabled=true;const q=P;r.onstop=()=>{const u=URL.createObjectURL(new Blob(b,{type:m})),a=document.createElement('a');a.href=u;a.download='video-'+q.producto.toLowerCase().normalize('NFD').replace(/[^a-z0-9]+/g,'-').replace(/^-|-$/g,'')+(m.includes('mp4')?'.mp4':'.webm');a.click();setTimeout(()=>URL.revokeObjectURL(u),6e4);grabando=false;$('ba').disabled=false;$('ba').textContent='Descargar';$('av').textContent='Listo, quedó en tus descargas.'};
r.start(500);await toca(0,d);const i=setInterval(()=>{if(!fuente||ahora()>=P.tot-.05){clearInterval(i);setTimeout(()=>r.state!=='inactive'&&r.stop(),150)}else $('ba').textContent='Grabando '+Math.round(ahora()/P.tot*100)+'%'},120);$('av').textContent='Se graba en tu equipo. No cambies de pestaña.'};

// Tu foto: reemplaza las de la IA sin salir de tu navegador
$('fo').onchange=async e=>{const f=e.target.files[0];if(!f||!P||grabando)return;try{const i=new Image();i.src=URL.createObjectURL(f);await i.decode();frena();P={...P,im:[i,i],fo:[foco(i),foco(i)],pal:paleta(i)};muestra(P);$('av').textContent='Tu foto no se sube: se queda en tu navegador.'}catch{$('av').textContent='No pude abrir esa foto. Prueba con un JPG o PNG.'}};

// Ejemplos ya hechos con este mismo motor
const EJ=[{"d": "/ej/0", "n": "Café en grano"}, {"d": "/ej/1", "n": "Zapatillas urbanas"}];const listos={};
async function ejemplo(i,ver){const e=EJ[i];document.querySelectorAll('#ej button').forEach((b,j)=>b.setAttribute('aria-pressed',i===j));if(!listos[i]){const[r,...v]=await Promise.all([fetch(e.d+'/g.json').then(z=>z.json()),...[0,1,2,3,4].map(n=>fetch(`${e.d}/v${n}.mp3`).then(z=>z.arrayBuffer()))]);listos[i]=await arma({...r,fotos:[e.d+'/0.jpg',e.d+'/1.jpg'],voces:v})}muestra(listos[i]);if(ver)toca(0)}
EJ.forEach((e,i)=>{const b=document.createElement('button');b.type='button';b.textContent=e.n;b.onclick=()=>{if(!grabando&&!ocupado)ejemplo(i,true)};$('ej').append(b)});
if(EJ.length)document.fonts.load(fu(80)).then(()=>document.fonts.load('600 20px Figtree')).then(()=>ejemplo(0)).catch(()=>{});

// Pedido a la IA, paso a paso
let ocupado=false;const paso=(k,v)=>{const l=document.querySelector(`#pasos [data-p=${k}]`);l.className=v};
const DICE={'cupo-dia':'Por hoy se acabó el cupo de IA. Vuelve mañana, o mira los ejemplos: están hechos con el mismo motor.','cupo-visita':'Ya hiciste tus cinco videos de hoy. Mañana puedes hacer más.',producto:'Escribe qué vendes, con tres letras o más.'};
$('fc').onsubmit=async ev=>{ev.preventDefault();if(ocupado||grabando)return;const av=$('av');av.textContent='';if($('q').value.trim().length<3){av.textContent=DICE.producto;$('q').focus();return}
audio().resume();ocupado=true;$('hz').disabled=true;$('hz').textContent='Haciendo tu video';$('pasos').hidden=false;['guion','foto','voz','arma'].forEach(k=>paso(k,''));paso('guion','va');const tono=$('to').value;
try{const r=await fetch('/api/video',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({producto:$('q').value,publico:$('pu').value,tono,llave:(location.hash.match(/^#llave=([\w-]+)$/)||[])[1]})});if(!r.ok){const e=await r.json().catch(()=>({}));throw Error(e.error||'x')}
const g={tono,fotos:[],voces:[]},l=r.body.pipeThrough(new TextDecoderStream()).getReader();let b='',fin=false;for(;;){const{done,value}=await l.read();b+=value||'';const ps=b.split('\n');b=ps.pop();for(const z of ps){if(!z)continue;const m=JSON.parse(z);if(m.p==='no')throw Error('no');if(m.p==='error')throw Error('ia');if(m.p==='guion'){Object.assign(g,m);paso('guion','ya');paso('foto','va');paso('voz','va');$('vg').textContent='«'+m.ganchos[0].t+'»'}
if(m.p==='foto'){g.fotos[m.i]='data:image/jpeg;base64,'+m.d;if(g.fotos[0]&&g.fotos[1])paso('foto','ya')}if(m.p==='voz'){g.voces[m.i]=bin(m.d).buffer;if([0,1,2,3,4].every(n=>g.voces[n]))paso('voz','ya')}if(m.p==='fin')fin=true}if(done)break}
if(!fin)throw Error('ia');paso('arma','va');const p=await arma(g);paso('arma','ya');document.querySelectorAll('#ej button').forEach(z=>z.setAttribute('aria-pressed',false));muestra(p,innerWidth<900);toca(0);av.textContent='Quedó listo. Descárgalo o cámbiale la foto por una tuya.'}
catch(e){av.textContent=DICE[e.message]||(e.message==='no'?'Con eso no puedo hacer un anuncio. Prueba con otro producto.':'Algo falló en el camino. Inténtalo de nuevo en un rato.');document.querySelectorAll('#pasos .va').forEach(z=>z.className='')}
ocupado=false;$('hz').disabled=false;$('hz').textContent='Crear mi video'};
