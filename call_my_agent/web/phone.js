const digits = document.querySelector('#digits');
const letters = ['', 'ABC', 'DEF', 'GHI', 'JKL', 'MNO', 'PQRS', 'TUV', 'WXYZ', '', '+', ''];
for (const [i, key] of [...'123456789*0#'].entries()) {
  const button = document.createElement('button');
  button.className = 'key';
  button.dataset.key = key;
  const name = key === '*' ? 'Стереть' : key === '#' ? 'Подтвердить' : key;
  button.title = name;
  button.setAttribute('aria-label', letters[i] ? key + letters[i] : name);
  button.innerHTML = `<b>${key}</b>${letters[i] ? '<small>' + letters[i] + '</small>' : ''}`;
  digits.append(button);
}

// Wind a projected spring around a cubic guide, shading each turn separately.
const cord = document.querySelector('#cord');
const ns = 'http://www.w3.org/2000/svg';
const guide = document.createElementNS(ns, 'path');
guide.setAttribute('d', 'M-21 369 C-77 364 -71 455 -43 492 C-16 530 46 561 80 518');
const length = guide.getTotalLength();
const turns = 24;
function stroke(d, width, color, offset = '') {
  const path = document.createElementNS(ns, 'path');
  path.setAttribute('d', d);
  path.setAttribute('stroke-width', width);
  path.setAttribute('stroke', color);
  if (offset) path.setAttribute('transform', offset);
  cord.append(path);
  return path;
}
function cable(d) {
  return [
    stroke(d, 8.8, '#6b000a'),
    stroke(d, 7.5, '#94000e', 'translate(0 -.45)'),
    stroke(d, 5.8, '#c52531', 'translate(-.35 -1.2)'),
    stroke(d, 2.2, '#f6606c', 'translate(-.7 -2.1)'),
  ];
}
cable('M0 369H-21');
stroke('M0 369H-7', 14, '#76010d');
stroke('M-2 367H-7', 7, '#c52531');
for (let i = 0; i < turns; i++) {
  let d = '';
  for (let j = 0; j <= 30; j++) {
    const t = j / 30;
    const dist = length * (i + t) / turns;
    const here = guide.getPointAtLength(dist);
    const a = guide.getPointAtLength(dist - 0.5);
    const b = guide.getPointAtLength(dist + 0.5);
    const angle = Math.atan2(b.y - a.y, b.x - a.x);
    const phase = t * Math.PI * 2;
    const normal = Math.sin(phase) * 12;
    const forward = (1 - Math.cos(phase)) * 6.5;
    const x = here.x + Math.cos(angle) * forward - Math.sin(angle) * normal;
    const y = here.y + Math.sin(angle) * forward + Math.cos(angle) * normal;
    d += (j ? 'L' : 'M') + x.toFixed(2) + ' ' + y.toFixed(2);
  }
  cable(d);
}
const end = cable('M80 518 Q92 508 91 473');
let lifted = false;
export function lift(on) {
  if (Boolean(on) === lifted) return;
  lifted = Boolean(on);
  document.querySelector('#device').classList.toggle('lifted', lifted);
  for (const path of end) {
    path.setAttribute('d', on ? 'M80 518 Q95 496 66 433' : 'M80 518 Q92 508 91 473');
  }
}

export function press(key) {
  const btn = document.querySelector(`[data-key="${key}"]`);
  if (!btn) return;
  btn.classList.add('pressed');
  setTimeout(() => btn.classList.remove('pressed'), 145);
}
