'use strict';

// Parse into an inert template, then rebuild only passive HTML/MathML. No
// model-supplied attributes, images or styles are copied onto the page.
function renderAnswer(answer) {
  const reply = document.createElement('div');
  reply.className = 'reply';
  if (!answer.markup) {
    reply.textContent = answer.text;
    return reply;
  }
  const html = new Set('p h1 h2 h3 h4 h5 h6 em strong del s ul ol li blockquote pre code hr br table thead tbody tr th td sup sub a'.split(' '));
  const math = new Set('math semantics annotation mrow mi mn mo mtext mspace mfrac msqrt mroot msup msub msubsup mover munder munderover mmultiscripts mprescripts none mtable mtr mtd mstyle mpadded mphantom menclose mfenced'.split(' '));
  const mathNS = 'http://www.w3.org/1998/Math/MathML';
  const inert = document.createElement('template');
  inert.innerHTML = answer.markup;
  function copy(source, parent) {
    for (const child of source.childNodes) {
      if (child.nodeType === Node.TEXT_NODE) { parent.append(child.textContent); continue; }
      if (child.nodeType !== Node.ELEMENT_NODE) continue;
      const tag = child.localName;
      let dest;
      if (child.namespaceURI === mathNS && math.has(tag)) {
        dest = document.createElementNS(mathNS, tag);
        for (const attr of ['display','encoding','mathvariant','displaystyle','stretchy','accent','accentunder','linethickness','columnalign','rowspacing','width','open','close','separators','notation']) {
          if (child.hasAttribute(attr)) dest.setAttribute(attr, child.getAttribute(attr));
        }
      } else if (child.namespaceURI === 'http://www.w3.org/1999/xhtml' && html.has(tag)) {
        dest = document.createElement(tag);
        if (tag === 'a') {
          try {
            const url = new URL(child.getAttribute('href'));
            if (['https:', 'http:'].includes(url.protocol)) { dest.href=url.href; dest.rel='noreferrer noopener'; }
          } catch { /* Keep the text of unsupported links. */ }
        }
      } else if (tag === 'img') { parent.append(child.getAttribute('alt') || ''); continue; }
      else if (tag === 'span' || tag === 'div') { copy(child,parent); continue; }
      else continue;
      copy(child,dest); parent.append(dest);
    }
  }
  try { copy(inert.content, reply); reply.classList.add('formatted'); }
  catch { reply.textContent = answer.text; }
  return reply;
}