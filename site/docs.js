// The docs' search, copy buttons and "On this page". The text to search is
// search.js, which scripts/site_docs.py writes; it is read at the first search.
(() => {
  const up = document.body.dataset.up;
  const ask = document.getElementById('ask');
  const found = document.getElementById('found');
  let loading, chosen = -1;

  const load = () => loading ||= new Promise((ready, failed) => {
    const script = document.createElement('script');
    script.src = up + 'search.js';
    script.onload = () => ready(window.flographDocs);
    script.onerror = () => { loading = null; failed(); };
    document.head.append(script);
  });

  // A word is found where a word begins, in either spelling and with or
  // without its last s: "color" finds "colours".
  const pattern = word => new RegExp('(?<![\\p{L}\\p{N}])' + word
    .replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    .replace(/colou?r/g, 'colou?r').replace(/i[sz]e/g, 'i[sz]e')
    .replace(/(.{3})s$/, '$1s?'), 'iu');

  function search(rows, text) {
    const words = text.toLowerCase().split(/\s+/).filter(Boolean);
    const each = words.map(pattern), whole = pattern(words.join(' '));
    const hits = [];
    for (const [url, title, name, heading, body, other, place] of rows) {
      let score = 0;
      const all = each.every(word => {
        const here = (word.test(title) && 14) + (word.test(heading) && 12)
          + (word.test(other) && 10) + (word.test(body) && 2);
        score += here;
        return here;
      });
      if (!all) continue;
      const first = !heading;
      if (first && title.toLowerCase() === words.join(' ')) score += 100;
      else if (first && whole.test(title)) score += 30;
      if (whole.test(heading)) score += 25;
      if (other && other.split(', ').some(o => o === words.join(' '))) score = Math.max(score, 90 - place / 10);
      else if (other && whole.test(other)) score += 15;
      if (words.length > 1 && whole.test(body)) score += 14;
      // what is found in a title alone leads to the page, not to each section
      if (!first && !each.some(w => w.test(heading) || w.test(body))) continue;
      hits.push({ url: url + (name ? '#' + name : ''), title, heading, body, other, score });
    }
    return { hits: hits.sort((a, b) => b.score - a.score).slice(0, 25), each };
  }

  // The words around the first one that was found, each of them marked.
  function piece(text, each) {
    const at = Math.min(...each.map(w => text.search(w)).filter(n => n >= 0), text.length);
    let from = at === text.length || at < 60 ? 0 : text.indexOf(' ', at - 50) + 1;
    const line = document.createElement('span');
    let rest = (from ? '… ' : '') + text.slice(from, from + 190);
    const any = new RegExp(each.map(w => w.source).join('|'), 'iu');
    for (let hit; (hit = any.exec(rest)) && hit[0];) {
      const mark = document.createElement('mark');
      mark.textContent = hit[0];
      line.append(rest.slice(0, hit.index), mark);
      rest = rest.slice(hit.index + hit[0].length);
    }
    line.append(rest);
    return line;
  }

  function close() {
    found.hidden = true;
    chosen = -1;
    ask.setAttribute('aria-expanded', 'false');
    ask.removeAttribute('aria-activedescendant');
  }

  function say(text) {
    const line = document.createElement('p');
    line.textContent = text;
    found.replaceChildren(line);
  }

  function show(rows) {
    const text = ask.value.trim();
    if (!text) return close();
    const { hits, each } = search(rows, text);
    chosen = -1;
    if (!hits.length) say('No page has all of these words. Try fewer, or another word for it.');
    else found.replaceChildren(...hits.map((hit, i) => {
      const link = document.createElement('a');
      link.href = up + hit.url;
      link.id = 'hit' + i;
      link.setAttribute('role', 'option');
      link.tabIndex = -1;
      const title = document.createElement('b');
      title.textContent = hit.title;
      link.append(title);
      if (hit.heading) {
        const where = document.createElement('i');
        where.textContent = '  ' + hit.heading;
        link.append(where);
      }
      const alias = hit.other && !each.some(w => w.test(hit.title) || w.test(hit.body));
      link.append(piece(alias ? 'Also found as: ' + hit.other : hit.body, each));
      return link;
    }));
    found.hidden = false;
    found.scrollTop = 0;
    ask.setAttribute('aria-expanded', 'true');
  }

  function choose(to) {
    const links = found.querySelectorAll('a');
    if (found.hidden || !links.length) return;
    links[chosen]?.removeAttribute('aria-selected');
    chosen = (to + links.length) % links.length;
    links[chosen].setAttribute('aria-selected', 'true');
    links[chosen].scrollIntoView({ block: 'nearest' });
    ask.setAttribute('aria-activedescendant', links[chosen].id);
  }

  const go = () => load().then(show, () => {
    say('The search could not be read. Check your connection and type again.');
    found.hidden = false;
  });
  ask.addEventListener('focus', () => load().catch(() => {}));
  ask.addEventListener('input', go);
  ask.addEventListener('click', () => { if (found.hidden && ask.value) go(); });
  ask.addEventListener('keydown', event => {
    if (event.key === 'ArrowDown') choose(chosen + 1);
    else if (event.key === 'ArrowUp') choose(chosen < 0 ? -1 : chosen - 1);
    else if (event.key === 'Enter') found.querySelectorAll('a')[Math.max(chosen, 0)]?.click();
    else if (event.key === 'Escape') { close(); return; }
    else return;
    event.preventDefault();
  });
  found.addEventListener('click', event => { if (event.target.closest('a')) close(); });
  document.addEventListener('pointerdown', event => { if (!event.target.closest('.box')) close(); });
  document.addEventListener('keydown', event => {
    const typing = event.target.closest?.('input, textarea, select');
    if ((event.key === '/' && !typing) || (event.key === 'k' && (event.ctrlKey || event.metaKey))) {
      event.preventDefault();
      ask.focus();
      ask.select();
    }
  });

  // A button that copies a text. An old browser, or a page without https, has
  // no clipboard to write to: there the text is copied as if it were selected.
  function copies(button, text) {
    const says = button.textContent;
    button.addEventListener('click', async () => {
      let done = true;
      try {
        await navigator.clipboard.writeText(text);
      } catch {
        const box = document.createElement('textarea');
        box.value = text;
        document.body.append(box);
        box.select();
        done = document.execCommand('copy');
        box.remove();
      }
      button.textContent = done ? 'Copied' : 'Not copied';
      setTimeout(() => { button.textContent = says; }, 2000);
    });
  }
  for (const button of document.querySelectorAll('[data-copy]')) {
    copies(button, button.dataset.copy);
  }
  // The drawing of a node, dragged onto flograph's canvas, is the same text.
  document.querySelector('main .node')?.addEventListener('dragstart', event => {
    const text = document.querySelector('.take [data-copy]').dataset.copy;
    event.dataTransfer.setData('text/plain', text);
    event.dataTransfer.effectAllowed = 'copy';
  });
  for (const block of document.querySelectorAll('main .code')) {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = 'Copy';
    copies(button, block.querySelector('pre').textContent);
    block.append(button);
  }

  // the page list starts at the page that is open
  const side = document.querySelector('.side'), here = side?.querySelector('[aria-current]');
  if (here && side.scrollHeight > side.clientHeight) {
    side.scrollTop = here.offsetTop - side.clientHeight / 3;
  }

  // "On this page" follows the reading
  const links = [...document.querySelectorAll('.toc a')];
  if (links.length) {
    const heads = links.map(a => document.getElementById(decodeURIComponent(a.hash.slice(1))));
    let last;
    const follow = () => {
      let now = heads.findLastIndex(head => head.getBoundingClientRect().top < 140);
      if (innerHeight + scrollY >= document.documentElement.scrollHeight - 2) now = heads.length - 1;
      if (now === last) return;
      links[last]?.classList.remove('now');
      links[now]?.classList.add('now');
      links[now]?.scrollIntoView({ block: 'nearest' });
      last = now;
    };
    addEventListener('scroll', follow, { passive: true });
    follow();
  }
})();
