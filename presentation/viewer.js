const image = document.querySelector('#slide_image');
const caption = document.querySelector('#slide_caption');
const title = document.querySelector('#current_title');
const previous = document.querySelector('#previous');
const next = document.querySelector('#next');
const select = document.querySelector('#slide_select');
const progress = document.querySelector('#progress');
const list = document.querySelector('#thumbnail_list');
const viewer = document.querySelector('#viewer');
const fullscreen = document.querySelector('#fullscreen');
const loadError = document.querySelector('#load_error');
let slides = [];
let current = 0;

function requestedIndex() {
  const requested = Number(new URLSearchParams(location.hash.slice(1)).get('slide'));
  return Number.isInteger(requested) && requested >= 1 ? requested - 1 : 0;
}

function showSlide(index) {
  if (!slides.length) return;
  current = Math.max(0, Math.min(slides.length - 1, index));
  const slide = slides[current];
  image.src = new URL(slide.src, location.href).href;
  image.alt = `슬라이드 ${current + 1}: ${slide.title}`;
  caption.textContent = `슬라이드 ${current + 1} / ${slides.length}: ${slide.title}`;
  title.textContent = slide.title;
  previous.disabled = current === 0;
  next.disabled = current === slides.length - 1;
  select.value = String(current);
  progress.value = String(current + 1);
  progress.setAttribute('aria-valuetext', `${current + 1} / ${slides.length}`);
  list.querySelectorAll('button').forEach((button, index) => {
    button.setAttribute('aria-pressed', String(index === current));
  });
  history.replaceState(null, '', `#slide=${current + 1}`);
  document.title = `${current + 1}/${slides.length} · 청년 맞춤 지원정보 Discord 봇`;
  const upcoming = slides[current + 1];
  if (upcoming) new Image().src = upcoming.src;
}

async function toggleFullscreen() {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else if (viewer.requestFullscreen) await viewer.requestFullscreen();
  } catch {
    fullscreen.title = '이 브라우저에서는 전체 화면을 열 수 없습니다.';
  }
}

previous.addEventListener('click', () => showSlide(current - 1));
next.addEventListener('click', () => showSlide(current + 1));
select.addEventListener('change', () => showSlide(Number(select.value)));
progress.addEventListener('input', () => showSlide(Number(progress.value) - 1));
fullscreen.addEventListener('click', toggleFullscreen);
window.addEventListener('hashchange', () => showSlide(requestedIndex()));
document.addEventListener('fullscreenchange', () => {
  const active = Boolean(document.fullscreenElement);
  fullscreen.textContent = active ? '전체 화면 닫기 ⛶' : '전체 화면 ⛶';
  fullscreen.setAttribute('aria-label', active ? '전체 화면 닫기' : '전체 화면으로 발표');
});
document.addEventListener('keydown', (event) => {
  if (event.altKey || event.ctrlKey || event.metaKey || event.isComposing) return;
  if (event.target.closest('input,select,textarea,[contenteditable="true"]')) return;
  if (event.key === ' ' && event.target.closest('button,a')) return;
  if (['ArrowRight', 'PageDown', ' '].includes(event.key)) {
    event.preventDefault();
    showSlide(current + 1);
  } else if (['ArrowLeft', 'PageUp'].includes(event.key)) {
    event.preventDefault();
    showSlide(current - 1);
  } else if (event.key === 'Home' || event.key === 'End') {
    event.preventDefault();
    showSlide(event.key === 'Home' ? 0 : slides.length - 1);
  } else if (event.key.toLowerCase() === 'f') {
    event.preventDefault();
    toggleFullscreen();
  }
});

let touchStart;
const frame = document.querySelector('#slide_frame');
frame.addEventListener('pointerdown', (event) => {
  if (event.pointerType === 'touch') touchStart = [event.clientX, event.clientY];
});
frame.addEventListener('pointercancel', () => { touchStart = undefined; });
frame.addEventListener('pointerup', (event) => {
  if (!touchStart) return;
  const dx = event.clientX - touchStart[0];
  const dy = event.clientY - touchStart[1];
  touchStart = undefined;
  if (Math.abs(dx) > 60 && Math.abs(dx) > Math.abs(dy)) showSlide(current + (dx < 0 ? 1 : -1));
});
image.addEventListener('error', () => { loadError.hidden = false; });
image.addEventListener('load', () => { loadError.hidden = true; });

try {
  const response = await fetch('./slides.json');
  if (!response.ok) throw new Error('목록을 읽지 못했습니다.');
  const manifest = await response.json();
  if (!Array.isArray(manifest.slides) || !manifest.slides.length) throw new Error('슬라이드가 없습니다.');
  slides = manifest.slides;
  select.replaceChildren();
  progress.max = String(slides.length);
  slides.forEach((slide, index) => {
    const number = String(index + 1).padStart(2, '0');
    select.add(new Option(`${number} / ${String(slides.length).padStart(2, '0')}`, String(index)));
    const item = document.createElement('li');
    const button = document.createElement('button');
    button.className = 'thumbnail';
    button.type = 'button';
    button.setAttribute('aria-label', `${index + 1}번 슬라이드: ${slide.title}`);
    const thumb = new Image();
    thumb.src = slide.src;
    thumb.alt = '';
    thumb.loading = 'lazy';
    thumb.width = 320;
    thumb.height = 180;
    const label = document.createElement('span');
    label.textContent = `${number}  ${slide.title}`;
    button.append(thumb, label);
    button.addEventListener('click', () => showSlide(index));
    item.append(button);
    list.append(item);
  });
  if (!viewer.requestFullscreen) fullscreen.hidden = true;
  showSlide(requestedIndex());
} catch {
  loadError.hidden = false;
  previous.disabled = true;
  next.disabled = true;
}
