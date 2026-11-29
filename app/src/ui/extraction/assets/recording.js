// One card owns the chooser, live meters and action for the entire session.
const legacyRecorderCard = (() => {
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  const names = ['麦克风', '系统声音', '混录'];
  const icons = [
    '<rect x="15.8" y="10.2" width="4.4" height="9.8" rx="2.2"/><path d="M13.5 16.5v1.2a4.5 4.5 0 0 0 9 0v-1.2M18 22.4v3m-2.5.1h5"/>',
    '<path d="M10.7 16h3.2l4.7-3.7v11.4L13.9 20h-3.2zM21.3 15.2a4.5 4.5 0 0 1 0 5.6m2.1-7.7a7.3 7.3 0 0 1 0 9.8"/>'
  ];
  const arc = 'M7.39 28.61a15 15 0 1 1 21.22 0';
  let card, group, trigger, clock, channels;
  let visible = false, reading = false, sending = false, epoch = 0;
  let timer = 0, busyLabel = 0;

  function option(name, i) {
    const face = i === 2 ? icon('mix') : `<svg viewBox="0 0 36 36" aria-hidden="true">
      <path class="meter-track" d="${arc}"/><path class="meter-level" pathLength="100" visibility="hidden" d="${arc}"/>
      <g class="meter-icon">${icons[i]}<g class="meter-slash"><path d="M10 10l16 16"/><path d="M10 10l16 16"/></g></g></svg>`;
    return `<div class="record-option"><button aria-label="${name}" onclick="setSource('${name}')"></button>
      <span class="${i===2?'mix-option':'meter-channel'}" aria-hidden="true">${face}<span class="meter-label">${name}${i===2?'':'<small></small>'}</span></span></div>`;
  }
  function markup() {
    return `<section class="recorder metered-recorder" data-phase="idle" aria-label="录音">
      <div class="recorder-head"><div class="recorder-title"><h3>录音<span class="rec-suffix" aria-hidden="true">中</span></h3>
      <span class="rec-timing" aria-hidden="true"><i class="recording-dot"></i><time id="recTime">00:00</time></span></div>
      <div class="rec-tools"><button class="recorder-folder" aria-label="设置录音保存位置" onclick="chooseFolder('record')">${icon('folder')}</button>
      <details class="meter-more" hidden><summary aria-label="更多录音操作">•••</summary><div>
      <button onclick="this.closest('details').open=false;chooseFolder('record')">录音文件夹</button>
      <button class="record-cancel" onclick="this.closest('details').open=false;recorderCard.confirmCancel()">取消录音</button></div></details></div></div>
      <div class="recorder-body"><div class="record-source" role="group" aria-label="声音来源">${names.map(option).join('')}</div>
      <button class="record-trigger" onclick="recorderCard.activate(event)"><span class="record-trigger-mark" aria-hidden="true"></span><span class="action-label">开始录音</span></button></div>
      <div class="meter-confirm" role="group" aria-label="放弃这次录音？" hidden>放弃这次录音？ <button onclick="recorderCard.dismissCancel()">继续录音</button><button onclick="recorderCard.dismissCancel();cancelRecord()">放弃录音</button></div>
      </section>`;
  }
  function select(value) {
    group.dataset.source = value;
    group.querySelectorAll('button').forEach(button => {
      button.setAttribute('aria-pressed', String(button.getAttribute('aria-label') === value));
    });
  }
  function setClock(text) {
    if (clock.textContent !== text) clock.textContent = text;
  }
  function paint(values) {
    if (values.length !== 3) return;
    const label = clockText(values[2]);
    if (clock.textContent !== label) {
      setClock(label);
      trigger.setAttribute('aria-label', '结束并保存，已录制'+label);
    }
    channels.forEach((row,i) => {
      if (row.dataset.selected !== 'true') return;
      const step = values[i];
      const display = reduced.matches && step > 0 ? 8 : step;
      if (row.dataset.step === String(display)) return;
      row.dataset.step = String(display);
      const level = row.querySelector('.meter-level');
      if (display > 0) level.setAttribute('stroke-dasharray', (100*display/12)+' 100');
      level.setAttribute('visibility', display > 0 ? 'visible' : 'hidden');
      const note = step === -1 ? '无输入信号' : step === -2 ? '音量暂不可用' : '';
      const small = row.querySelector('small');
      if (small.textContent !== note) small.textContent = note;
      const text = names[i]+'，'+(note || (step > 0 ? '有声音' : '无声'));
      if (row.getAttribute('aria-label') !== text) row.setAttribute('aria-label', text);
    });
  }
  function read() {
    if (reading || !bridge) return;
    reading = true;
    const version = epoch;
    bridge.recordingLevels(values => {
      reading = false;
      if (version === epoch && Array.isArray(values)) paint(values);
    });
  }
  function schedule() {
    ++epoch;
    clearInterval(timer);
    if (card?.dataset.phase === 'live' && visible && !document.hidden) {
      read();
      timer = setInterval(read, reduced.matches ? 500 : 125);
    }
  }
  function mount() {
    card = document.querySelector('.metered-recorder');
    group = card.querySelector('.record-source');
    trigger = card.querySelector('.record-trigger');
    clock = card.querySelector('time');
    channels = [...group.querySelectorAll('.meter-channel')];
    const observer = new IntersectionObserver(([entry]) => {
      visible = entry.isIntersecting;
      schedule();
    });
    observer.observe(card);
    document.addEventListener('visibilitychange',schedule);
    reduced.addEventListener('change',schedule);
  }
  function update() {
    const phase = recordStopRetry ? 'retry' : recordBusy === '正在准备录音' ? 'preparing'
                  : recordBusy ? 'saving' : recording ? 'live' : 'idle';
    const monitoring = ['live','saving','retry'].includes(phase);
    const changed = card.dataset.phase !== phase || card.dataset.source !== source;
    card.dataset.phase = phase;
    card.dataset.source = source;
    card.dataset.monitor = String(monitoring);
    select(source);
    const folder = card.querySelector('.recorder-folder'), menu = card.querySelector('.meter-more');
    folder.title = '录音保存到：'+recordFolder;
    folder.hidden = recording;
    menu.hidden = !recording;
    if (!recording) {
      menu.open = false;
      card.querySelector('.meter-confirm').hidden = true;
    }
    group.querySelectorAll('button').forEach(button => { button.hidden = recording; });
    card.querySelector('.rec-suffix').setAttribute('aria-hidden', String(phase !== 'live'));
    card.querySelector('.rec-timing').setAttribute('aria-hidden', String(!monitoring));
    setClock(monitoring ? recordTime() : '00:00');
    const normal = monitoring ? '结束并保存' : '开始录音';
    const action = recordStopRetry ? '重试停止' : recordBusy || normal;
    trigger.disabled = sending || Boolean(recordBusy);
    trigger.setAttribute('aria-label', phase === 'live' ? normal+'，已录制'+recordTime() : action);
    const label = trigger.querySelector('.action-label');
    clearTimeout(busyLabel);
    if (recordBusy && !recordStopRetry) {
      // Keep short device handoffs from flashing a succession of progress labels.
      busyLabel = setTimeout(() => { label.textContent = action; }, 150);
    } else label.textContent = action;
    if (!changed) return;
    channels.forEach((row,i) => {
      const selected = source === '混录' || source === names[i];
      row.dataset.selected = String(selected);
      row.setAttribute('role','img');
      row.setAttribute('aria-hidden',String(!monitoring));
      row.setAttribute('aria-label',names[i]+'，'+(selected?'等待读数':'未录制'));
      row.querySelector('.meter-level').setAttribute('visibility','hidden');
      row.querySelector('small').textContent = '';
      delete row.dataset.step;
    });
    schedule();
  }
  async function activate(event) {
    if (sending || recordBusy || event.detail > 1) return;
    sending = true;
    trigger.disabled = true;
    try { await act('record'); }
    finally {
      sending = false;
      trigger.disabled = Boolean(recordBusy);
      if (event.detail === 0 && document.activeElement === document.body && !trigger.disabled) {
        trigger.focus({preventScroll:true});
      }
    }
  }
  function confirmCancel(){
    const box = card.querySelector('.meter-confirm');
    box.hidden = false;
    box.querySelector('button').focus();
  }
  function dismissCancel(){
    card.querySelector('.meter-confirm').hidden = true;
    card.querySelector('summary').focus();
  }
  document.addEventListener('keydown',e=>{
    if(e.key==='Escape' && card && !card.querySelector('.meter-confirm').hidden)dismissCancel();
  });
  return {markup,mount,select,update,activate,confirmCancel,dismissCancel};
})();
