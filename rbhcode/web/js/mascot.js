const MIN_HOLD = 900;
const URGENT = new Set(["waiting", "error", "happy"]);

let uid = 0;

const svg = (id) => `
<svg viewBox="0 0 120 120" focusable="false" aria-hidden="true">
  <defs>
    <linearGradient id="${id}b" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#7BD0FF"/><stop offset=".5" stop-color="#1E9BFF"/><stop offset="1" stop-color="#2B6FE0"/>
    </linearGradient>
    <linearGradient id="${id}w" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#FFC8D7"/><stop offset=".45" stop-color="#FF9DB5"/><stop offset="1" stop-color="#F0668A"/>
    </linearGradient>
    <linearGradient id="${id}f" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#0A0E14"/><stop offset="1" stop-color="#101826"/>
    </linearGradient>
  </defs>
  <g class="m-body">
    <g class="m-ant">
      <rect x="58.5" y="15" width="3" height="14" rx="1.5" fill="#2B6FE0"/>
      <circle class="m-glow" cx="60" cy="12" r="10"/>
      <circle class="m-bulb" cx="60" cy="12" r="5.5"/>
    </g>
    <g class="m-arm m-arm-l"><rect x="8" y="64" width="12" height="26" rx="6" fill="#1E9BFF"/></g>
    <g class="m-arm m-arm-r"><rect x="100" y="64" width="12" height="26" rx="6" fill="#1E9BFF"/></g>
    <rect x="32" y="98" width="20" height="13" rx="6.5" fill="#2B6FE0"/>
    <rect x="68" y="98" width="20" height="13" rx="6.5" fill="#2B6FE0"/>
    <rect x="16" y="26" width="88" height="78" rx="32" fill="url(#${id}b)"/>
    <g class="m-bow" transform="translate(0 3.5)">
      <path d="M33 26C27 22 21 17 17.5 16Q15.5 15.5 15.5 18V34Q15.5 36.5 17.5 36C21 35 27 30 33 26z" fill="url(#${id}w)"/>
      <path d="M33 26C39 22 45 17 48.5 16Q50.5 15.5 50.5 18V34Q50.5 36.5 48.5 36C45 35 39 30 33 26z" fill="url(#${id}w)"/>
      <rect x="30" y="22.5" width="6" height="7" rx="2.6" fill="#D95078"/>
    </g>
    <rect x="26" y="40" width="68" height="44" rx="20" fill="url(#${id}f)"/>

    <g class="m-look"><g class="m-eyes">
      <g class="m-eye"><ellipse cx="46" cy="58" rx="5.5" ry="7.5" fill="#6CC8FF"/><circle cx="48" cy="55" r="2" fill="#fff"/><path d="M40 52l-5-3.4" stroke="#6CC8FF" stroke-width="2.4" stroke-linecap="round" fill="none"/></g>
      <g class="m-eye"><ellipse cx="74" cy="58" rx="5.5" ry="7.5" fill="#6CC8FF"/><circle cx="76" cy="55" r="2" fill="#fff"/><path d="M80 52l5-3.4" stroke="#6CC8FF" stroke-width="2.4" stroke-linecap="round" fill="none"/></g>
    </g></g>
    <g class="m-eyes-happy" fill="none" stroke="#6CC8FF" stroke-width="3.6" stroke-linecap="round">
      <path d="M40 62q6-10 12 0"/><path d="M68 62q6-10 12 0"/>
    </g>
    <g class="m-brows" stroke="#6CC8FF" stroke-width="2.6" stroke-linecap="round">
      <path d="M39 49l13-4"/><path d="M68 45l13 4"/>
    </g>
    <ellipse cx="35" cy="69" rx="5.5" ry="3.2" fill="#FF8FA3" opacity=".5"/>
    <ellipse cx="85" cy="69" rx="5.5" ry="3.2" fill="#FF8FA3" opacity=".5"/>

    <path class="m-smile" d="M54 71q6 6.5 12 0" fill="none" stroke="#6CC8FF" stroke-width="3" stroke-linecap="round"/>
    <circle class="m-o" cx="60" cy="73" r="2.6" fill="none" stroke="#6CC8FF" stroke-width="2.6"/>
    <ellipse class="m-talk" cx="60" cy="73" rx="4.5" ry="3.6" fill="#6CC8FF"/>
    <path class="m-grin" d="M52 69q8 12 16 0z" fill="#6CC8FF" stroke="#6CC8FF" stroke-width="2" stroke-linejoin="round"/>
    <path class="m-sad" d="M54 76q6-6 12 0" fill="none" stroke="#6CC8FF" stroke-width="3" stroke-linecap="round"/>

    <g class="m-thought" fill="#8CC4FF">
      <circle cx="91" cy="22" r="2.2"/><circle cx="99" cy="15" r="3"/><circle cx="108" cy="8" r="3.9"/>
    </g>
    <g class="m-cog" fill="none" stroke="#8CC4FF">
      <circle cx="104" cy="15" r="5.5" stroke-width="3" stroke-dasharray="2.9 2.9"/><circle cx="104" cy="15" r="2.6" stroke-width="1.6"/>
    </g>
    <g class="m-sparks" fill="#8CC4FF">
      <path d="M12 22l1.6-4.4L18 16l-4.4-1.6L12 10l-1.6 4.4L6 16l4.4 1.6z"/>
      <path d="M108 18l1.9-5.1L115 11l-5.1-1.9L108 4l-1.9 5.1L101 11l5.1 1.9z"/>
      <path d="M110 46l1.2-3.3L114.5 41.5l-3.3-1.2L110 37l-1.2 3.3-3.3 1.2 3.3 1.2z"/>
    </g>
    <path class="m-drop" d="M101 31q5 7 0 11.5q-5-4.5 0-11.5z" fill="#DFF3FF"/>
  </g>
</svg>`;

export function mascot({ size = 48, state = "idle" } = {}) {
  const el = document.createElement("span");
  el.className = "mascot";
  el.style.width = el.style.height = `${size}px`;
  el.innerHTML = svg(`bit${++uid}`);
  el.dataset.state = state;
  let timer = 0, hold = 0, shownAt = 0;
  const apply = (mood) => {
    clearTimeout(hold);
    if (el.dataset.state !== mood) { el.dataset.state = mood; shownAt = performance.now(); }
  };
  el.set = (mood) => {
    clearTimeout(timer);
    clearTimeout(hold);
    if (mood === el.dataset.state) return;
    const wait = shownAt + MIN_HOLD - performance.now();
    if (URGENT.has(mood) || wait <= 0) apply(mood);
    else hold = setTimeout(() => apply(mood), wait);
  };
  el.react = (mood = "happy", ms = 1500) => {
    const back = el.dataset.state === mood ? "idle" : el.dataset.state;
    clearTimeout(timer); clearTimeout(hold);
    el.dataset.state = "idle"; void el.getBoundingClientRect(); apply(mood);
    timer = setTimeout(() => apply(back), ms);
  };
  el.track = () => {
    let raf = 0;
    const move = (e) => {
      if (!el.isConnected) { removeEventListener("pointermove", move); return; }
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => {
        const r = el.getBoundingClientRect();
        const dx = e.clientX - (r.left + r.width / 2), dy = e.clientY - (r.top + r.height / 2);
        const k = Math.max(r.width, 90);
        el.style.setProperty("--lx", (Math.max(-1, Math.min(1, dx / k)) * 3.4).toFixed(2));
        el.style.setProperty("--ly", (Math.max(-1, Math.min(1, dy / k)) * 2.6).toFixed(2));
      });
    };
    addEventListener("pointermove", move, { passive: true });
    return el;
  };
  return el;
}
