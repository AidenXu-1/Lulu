// The desktop bridge owns all recording state, levels and elapsed time.
let deckState, recorderCard = legacyRecorderCard;
const dualRecorderCard = (() => {
  const names = ['麦克风','系统声音'];
  const glyphs = [
    '<rect x="14.6" y="8.8" width="6.8" height="12" rx="3.4"/><path d="M11.8 16.8v1.1a6.2 6.2 0 0 0 12.4 0v-1.1M18 24.2v3.3m-3.1.1h6.2"/>',
    '<path d="M9.6 15.6h4.3l5.3-4.1v13l-5.3-4.1H9.6zM22.1 15a4.6 4.6 0 0 1 0 6m2.5-8.5a8.1 8.1 0 0 1 0 11"/>'
  ];
  const reduced = matchMedia('(prefers-reduced-motion:reduce)');
  let card, tracks, visible=false, reading=false, pending=false, timer=0, epoch=0, lastPhase='';
  const history=[[],[]];
  function markup() {
    const panels=names.map((name,i)=>`<div class="d-track"><div class="d-head">
      <svg class="d-gauge" viewBox="0 0 36 36" aria-hidden="true"><path class="d-ring" d="M7.4 28.6a15 15 0 1 1 21.2 0"/>
      <path class="d-level" pathLength="12" stroke-dasharray="12 16" visibility="hidden" d="M7.4 28.6a15 15 0 1 1 21.2 0"/>
      <g>${glyphs[i]}</g><g class="d-slash"><path d="M9 9l18 18"/><path d="M9 9l18 18"/></g></svg>
      <b>${name}</b><button class="d-switch" role="switch" aria-label="录入${name}" aria-checked="false" data-bit="${i+1}"><i></i></button></div>
      <canvas aria-label="${name}波形"></canvas></div>`).join('');
    return `<section class="recorder dual-recorder" aria-label="录音"><div class="d-bar"><h3>录音</h3>
      <button class="d-play" hidden>回听录音</button><button class="d-cancel" hidden>放弃</button>
      <button class="d-folder" aria-label="设置录音保存位置" onclick="chooseFolder('record')">${icon('folder')}</button></div>
      <div class="d-tracks">${panels}</div><div class="d-bottom">
      <button class="d-primary"><svg viewBox="0 0 16 16" aria-hidden="true"><path/></svg><span>开始录音</span></button>
      <div class="d-time"><time id="recTime">00:00</time><span role="status"></span></div>
      <button class="d-stop"><svg viewBox="0 0 16 16" aria-hidden="true"><rect x="3" y="3" width="10" height="10" rx="1.7"/></svg><span>结束录音</span></button></div>
      <div class="d-confirm" hidden>放弃这次录音？ <button>保留</button><button>放弃录音</button></div></section>`;
  }
  function paint(track, values) {
    const canvas=track.querySelector('canvas'), ctx=canvas.getContext('2d');
    const w=canvas.clientWidth,h=canvas.clientHeight,scale=Math.min(2,devicePixelRatio||1);
    if(!w||!h)return;
    if(canvas.width!==Math.round(w*scale)||canvas.height!==Math.round(h*scale)){
      canvas.width=Math.round(w*scale);canvas.height=Math.round(h*scale);
    }
    ctx.setTransform(scale,0,0,scale,0,0);ctx.clearRect(0,0,w,h);
    const n=Math.max(8,Math.floor(w/4.6)), size=Math.max(64,values.length);
    ctx.lineWidth=2;ctx.lineCap='round';
    for(let i=0;i<n;i++){
      let peak=0;
      for(let j=Math.floor(i*size/n);j<Math.ceil((i+1)*size/n);j++)peak=Math.max(peak,values[j]||0);
      const half=peak?Math.max(1,h*.45*Math.pow(10,(peak-12)*.09)):.2;
      ctx.strokeStyle=peak?'#386d7b':'#b1c7cc';
      const x=(i+.5)*w/n;
      ctx.beginPath();ctx.moveTo(x,h/2-half);ctx.lineTo(x,h/2+half);ctx.stroke();
    }
  }
  function showWave(){
    tracks.forEach((track,i)=>paint(track,deckState.phase==='done'?(deckState.peaks[i]||[]):history[i]));
  }
  function setClock(sec){
    const time=card.querySelector('time'), value=clockText(Math.floor(sec||0));
    if(time.textContent!==value)time.textContent=value;
  }
  function read(){
    if(reading||!bridge)return;
    const version=epoch;reading=true;
    bridge.recordingLevels(values=>{
      reading=false;
      if(version!==epoch||!Array.isArray(values)||values.length!==3)return;
      setClock(values[2]);
      if(deckState.phase!=='live')return;
      tracks.forEach((track,i)=>{
        const value=(deckState.mask&(i+1))?Math.max(0,values[i]):0;
        const step=reduced.matches&&value?8:value;
        const arc=track.querySelector('.d-level');
        if(track.dataset.step!==String(step)){
          track.dataset.step=String(step);
          arc.setAttribute('visibility',step?'visible':'hidden');
          arc.setAttribute('stroke-dashoffset',12-step);
        }
        history[i].push(value);if(history[i].length>64)history[i].shift();
        paint(track,history[i]);
      });
    });
  }
  function schedule(){
    ++epoch;clearInterval(timer);
    if(!visible||document.hidden)return;
    if(deckState.phase==='live'||deckState.playing){read();timer=setInterval(read,reduced.matches?500:125)}
    else showWave();
  }
  async function send(op,bit){
    if(pending||deckState.busy)return;
    pending=true;
    try{await call('record_control',bit?{op,bit}:{op})}
    catch(error){toast(error.message)}
    finally{pending=false}
  }
  function mount(){
    card=document.querySelector('.dual-recorder');tracks=[...card.querySelectorAll('.d-track')];
    tracks.forEach((track,i)=>track.querySelector('button').onclick=()=>send('input',i+1));
    card.querySelector('.d-primary').onclick=e=>{if(e.detail<2)send(({live:'pause',paused:'resume'})[deckState.phase]||'start')};
    card.querySelector('.d-stop').onclick=()=>send('finish');
    card.querySelector('.d-play').onclick=()=>send('play');
    const dialog=card.querySelector('.d-confirm');
    card.querySelector('.d-cancel').onclick=()=>{dialog.hidden=false;dialog.querySelector('button').focus()};
    dialog.firstElementChild.onclick=()=>{dialog.hidden=true;card.querySelector('.d-cancel').focus()};
    dialog.lastElementChild.onclick=()=>{dialog.hidden=true;send('discard')};
    card.addEventListener('keydown',e=>{if(e.key==='Escape'&&!dialog.hidden)dialog.firstElementChild.click()});
    new ResizeObserver(()=>{if(visible&&!document.hidden)showWave()}).observe(card);
    new IntersectionObserver(([entry])=>{visible=entry.isIntersecting;schedule()}).observe(card);
    document.addEventListener('visibilitychange',schedule);reduced.addEventListener('change',schedule);
  }
  function update(){
    const {phase,mask,busy,saved,playing}=deckState;
    const running=phase==='live', paused=phase==='paused', retry=phase==='retry';
    if((running||phase==='preparing')&&['','idle','done'].includes(lastPhase))history.forEach(h=>h.length=0);
    if(phase==='idle')history.forEach(h=>h.length=0);
    if(phase!==lastPhase||!running)setClock(deckState.seconds);
    lastPhase=phase;card.dataset.phase=phase;
    card.querySelector('.d-folder').title='录音保存到：'+recordFolder;
    const primary=card.querySelector('.d-primary'),end=card.querySelector('.d-stop');
    primary.disabled=busy||retry;end.disabled=busy||!(running||paused||retry);
    primary.querySelector('span').textContent=running?'暂停录音':paused?'继续录音':'开始录音';
    primary.querySelector('path').setAttribute('d',running?'M3 2.5h3.5v11H3zm6.5 0H13v11H9.5z':'m4 2.5 9 5.5-9 5.5Z');
    end.querySelector('span').textContent=retry?'重试保存':'结束录音';
    card.querySelector('[role=status]').textContent=playing?'回听中':({idle:'待录制',preparing:'准备中',live:'录音中',paused:'已暂停',saving:'保存中',retry:'待保存',done:'已保存'})[phase];
    const play=card.querySelector('.d-play');
    play.hidden=!saved||!['done','idle'].includes(phase);play.textContent=playing?'暂停回听':'回听录音';
    card.querySelector('.d-cancel').hidden=busy||!(running||paused||retry);
    if(!running&&!paused&&!retry)card.querySelector('.d-confirm').hidden=true;
    tracks.forEach((track,i)=>{
      const on=Boolean(mask&(i+1)),sw=track.querySelector('button');
      sw.setAttribute('aria-checked',String(on));sw.disabled=busy||retry||playing;
      track.dataset.on=String(on);
      if(!running||!on){track.dataset.step='';track.querySelector('.d-level').setAttribute('visibility','hidden')}
    });
    schedule();
  }
  return {markup,mount,update};
})();
