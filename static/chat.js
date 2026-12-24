/* MyKnowledge chat page. Talks only to this app's own /api/chat/* and /api/avatar/* endpoints. */
(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  // Absolute URLs from the origin: fetch() rejects relative URLs when the page was opened
  // with credentials in its address (https://user:password@host/).
  const api = (path) => new URL(path, window.location.origin).href;
  const log = $('log');
  const form = $('composer');
  const input = $('question');
  const sendButton = $('send');
  const newButton = $('new-conversation');
  const voiceButton = $('voice-toggle');
  const micButton = $('mic');
  const tagline = $('tagline');
  const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)');

  let sessionId = null;
  let busy = false;
  let ended = false;
  let voiceOn = false; // voice mode: the voice agent, answers read aloud sentence by sentence

  const TAGLINE_TEXT = 'Ask a question. Every answer lists the passages it comes from.';
  const TAGLINE_VOICE = 'Voice mode: ask by typing or with the microphone. Answers are read aloud as they arrive.';
  const HOLDING_LINE = "Let me check ZS's knowledge on that.";
  const SPECIALIST_LINE = "This one needs a deeper look from one of ZS's specialist agents. It will take a couple of minutes.";
  const SORRY_LINE = 'Sorry, I could not finish that answer. Please ask again.';

  // ---- speech out (the browser's own text-to-speech, nothing leaves the device) ----

  const synth = window.speechSynthesis;
  const canSpeak = Boolean(synth && window.SpeechSynthesisUtterance);
  let voice = null;
  let stopControl = null; // the "Stop speaking" button of the latest voice turn

  function pickVoice() {
    const voices = synth.getVoices().filter((v) => /^en/i.test(v.lang));
    const natural = (v) => /natural|online|neural|google/i.test(v.name);
    voice = voices.find((v) => natural(v) && /en-(GB|IN)/i.test(v.lang))
      || voices.find(natural)
      || voices.find((v) => /en-(GB|IN|US)/i.test(v.lang))
      || voices[0] || null;
  }
  if (canSpeak) {
    pickVoice();
    synth.addEventListener('voiceschanged', pickVoice);
  }

  function refreshStopControl() {
    // speechSynthesis reports "speaking" a little late, so check after the queue has moved on.
    setTimeout(() => {
      if (stopControl) stopControl.hidden = !(synth.speaking || synth.pending);
    }, 120);
  }

  function speak(text, node) {
    if (!canSpeak || !voiceOn || !text) return;
    // "ZS" reads better as two letters than as a word.
    const utterance = new SpeechSynthesisUtterance(text.replace(/\bZS\b/g, 'Z S'));
    if (voice) utterance.voice = voice;
    utterance.lang = voice ? voice.lang : 'en-US';
    utterance.onstart = () => {
      if (node) node.classList.add('is-speaking');
      refreshStopControl();
    };
    utterance.onend = utterance.onerror = () => {
      if (node) node.classList.remove('is-speaking');
      refreshStopControl();
    };
    synth.speak(utterance);
    refreshStopControl();
  }

  function stopSpeaking() {
    if (!canSpeak) return;
    synth.cancel();
    log.querySelectorAll('.is-speaking').forEach((n) => n.classList.remove('is-speaking'));
    if (stopControl) stopControl.hidden = true;
  }

  // ---- speech in (the browser's speech recognition; Chrome and Edge send the audio to their cloud service) ----

  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  let recognition = null;

  function setListening(on) {
    micButton.classList.toggle('is-listening', on);
    micButton.setAttribute('aria-pressed', String(on));
    micButton.setAttribute('aria-label', on ? 'Stop listening' : 'Ask by speaking');
    micButton.title = on ? 'Stop listening' : 'Ask by speaking';
    input.placeholder = on ? 'Listening…' : 'Ask a question';
  }

  function listen() {
    if (recognition) {
      recognition.stop();
      return;
    }
    stopSpeaking();
    const rec = new Recognition();
    rec.lang = 'en-US';
    rec.interimResults = true;
    rec.continuous = false;
    rec.maxAlternatives = 1;
    const before = input.value.trim();
    let heard = '';

    rec.onresult = (event) => {
      heard = Array.from(event.results).map((r) => r[0].transcript).join('').trim();
      input.value = before ? `${before} ${heard}` : heard;
      autosize();
    };
    rec.onerror = (event) => {
      if (event.error === 'not-allowed' || event.error === 'service-not-allowed') {
        showPageNotice('Microphone access is blocked. Allow it in the browser’s address bar, then try again.');
      } else if (event.error === 'network') {
        showPageNotice('Speech recognition needs an internet connection. You can still type your question.');
      } else if (event.error !== 'no-speech' && event.error !== 'aborted') {
        showPageNotice('The microphone did not work. You can still type your question.');
      }
    };
    rec.onend = () => {
      recognition = null;
      setListening(false);
      updateControls();
      // In voice mode a spoken question is sent straight away, like talking to the avatar.
      if (voiceOn && heard && !busy) submit(input.value);
    };

    recognition = rec;
    setListening(true);
    try {
      rec.start();
    } catch (_) {
      recognition = null;
      setListening(false);
    }
  }

  function showPageNotice(message) {
    const turn = addTurn(null);
    turn.root.insertBefore(el('p', 'notice error', message), turn.think);
    turn.root.scrollIntoView({ block: 'nearest', behavior: behavior() });
  }

  // ---- sanitising: answers can quote document text, so never trust the HTML ----

  DOMPurify.addHook('afterSanitizeAttributes', (node) => {
    if (node.tagName === 'A') {
      node.setAttribute('target', '_blank');
      node.setAttribute('rel', 'noopener noreferrer');
    }
  });
  const PURIFY = {
    FORBID_ATTR: ['style'],
    FORBID_TAGS: ['style', 'img', 'form', 'input', 'button', 'textarea', 'select'],
  };

  // ---- small helpers -----------------------------------------------------------

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function behavior() {
    return reduceMotion.matches ? 'auto' : 'smooth';
  }

  function autosize() {
    input.style.height = 'auto';
    input.style.height = Math.min(input.scrollHeight + 2, 144) + 'px';
  }

  function updateControls() {
    const locked = busy || !sessionId || ended;
    input.disabled = locked;
    sendButton.disabled = locked;
    newButton.disabled = busy;
    voiceButton.disabled = busy;
    micButton.disabled = locked;
    log.querySelectorAll('.suggestion').forEach((b) => { b.disabled = locked; });
    if (!locked && document.activeElement === document.body) {
      input.focus({ preventScroll: true });
    }
  }

  async function readDetail(res) {
    try {
      const body = await res.json();
      if (typeof body.detail === 'string') return body.detail;
      if (Array.isArray(body.detail) && body.detail[0] && body.detail[0].msg) return body.detail[0].msg;
    } catch (_) { /* not JSON */ }
    return `The assistant could not be reached (error ${res.status}).`;
  }

  // ---- building the transcript -------------------------------------------------

  function makeThinking() {
    const box = el('div', 'thinking');
    box.setAttribute('role', 'status');
    const dots = el('span', 'dots');
    dots.setAttribute('aria-hidden', 'true');
    dots.append(el('i'), el('i'), el('i'));
    box.append(dots, el('span', null, 'Searching the knowledge base'));
    return box;
  }

  function addTurn(question) {
    const root = el('section', 'turn');
    if (question) root.append(el('p', 'question', question));
    const think = makeThinking();
    think.hidden = true;
    root.append(think);
    log.append(root);
    return { root, think };
  }

  function addNotice(turn, message, onRetry) {
    const notice = el('p', 'notice error', message);
    if (onRetry) {
      const retry = el('button', 'link-button', 'Try again');
      retry.type = 'button';
      retry.addEventListener('click', onRetry);
      notice.append(retry);
    }
    turn.root.insertBefore(notice, turn.think);
  }

  function renderSources(citations) {
    const details = el('details', 'sources');
    const label = `View sources (${citations.length})`;
    const summary = el('summary', null, label);
    const list = el('ol', 'source-list');

    citations.forEach((c) => {
      const item = el('li', 'source');
      if (c.position != null) {
        item.dataset.position = String(c.position);
        item.value = c.position;
      }
      item.append(el('h3', 'source-title', c.title));
      if (c.excerpt) item.append(el('blockquote', 'excerpt', c.excerpt));
      list.append(item);
    });

    details.append(summary, list);
    details.addEventListener('toggle', () => {
      summary.textContent = details.open ? 'Hide sources' : label;
    });

    function open(position) {
      details.open = true;
      const target = list.querySelector(`[data-position="${position}"]`);
      if (!target) return;
      list.querySelectorAll('.is-active').forEach((n) => n.classList.remove('is-active'));
      void target.offsetWidth; // restart the highlight animation
      target.classList.add('is-active');
      target.scrollIntoView({ block: 'nearest', behavior: behavior() });
    }

    return { root: details, open };
  }

  // Turn "[2]" in the answer text into a button that opens source 2.
  function linkCitationMarkers(root, citations, sources) {
    const known = new Set(citations.map((c) => c.position).filter((p) => p != null));
    if (!known.size || !sources) return;

    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        if (node.parentElement.closest('a, code, pre')) return NodeFilter.FILTER_REJECT;
        return /\[\d+\]/.test(node.nodeValue) ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP;
      },
    });
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);

    nodes.forEach((node) => {
      const fragment = document.createDocumentFragment();
      node.nodeValue.split(/(\[\d+\])/).forEach((part) => {
        const match = /^\[(\d+)\]$/.exec(part);
        if (match && known.has(Number(match[1]))) {
          const number = Number(match[1]);
          const button = el('button', 'cite-ref', match[1]);
          button.type = 'button';
          button.setAttribute('aria-label', `Show source ${number}`);
          button.addEventListener('click', () => sources.open(number));
          const sup = el('sup');
          sup.append(button);
          fragment.append(sup);
        } else if (part) {
          fragment.append(document.createTextNode(part));
        }
      });
      node.replaceWith(fragment);
    });
  }

  function renderSuggestions(labels) {
    const row = el('div', 'suggestions');
    labels.forEach((label) => {
      const button = el('button', 'suggestion', label);
      button.type = 'button';
      button.addEventListener('click', () => submit(label));
      row.append(button);
    });
    return row;
  }

  function appendAnswer(turn, event) {
    const citations = event.citations || [];
    const reply = el('div', 'reply');
    const sources = citations.length ? renderSources(citations) : null;

    if (event.markdown) {
      const answer = el('div', 'answer');
      answer.innerHTML = DOMPurify.sanitize(marked.parse(event.markdown, { gfm: true }), PURIFY);
      linkCitationMarkers(answer, citations, sources);
      reply.append(answer);
    }
    if (sources) reply.append(sources.root);
    if (event.suggestions && event.suggestions.length) reply.append(renderSuggestions(event.suggestions));

    turn.root.insertBefore(reply, turn.think);
    updateControls();
  }

  // ---- talking to the server ---------------------------------------------------

  async function startSession() {
    if (voiceOn) {
      // One voice-agent conversation per visitor, kept for follow-ups ("Yes, please").
      const res = await fetch(api('/api/avatar/sessions'), { method: 'POST' });
      if (!res.ok) throw new Error(await readDetail(res));
      const data = await res.json();
      sessionId = data.sessionId;
      return {
        greeting: 'Voice mode is on. Type or tap the microphone to ask, and the answer is read aloud as it '
          + 'arrives. Voice answers are written for listening, so they do not list sources.',
      };
    }
    const res = await fetch(api('/api/chat/start'), { method: 'POST' });
    if (!res.ok) throw new Error(await readDetail(res));
    const data = await res.json();
    sessionId = data.session_id;
    return data;
  }

  function endVoiceSession() {
    if (voiceOn && sessionId) {
      fetch(api(`/api/avatar/sessions/${encodeURIComponent(sessionId)}`), { method: 'DELETE', keepalive: true })
        .catch(() => {});
    }
  }

  // ---- voice turns -------------------------------------------------------------

  function setThinkingLabel(turn, text) {
    turn.think.querySelector('span:last-child').textContent = text;
  }

  function voiceAnswer(turn) {
    if (turn.spoken) return turn.spoken;
    const reply = el('div', 'reply');
    const answer = el('div', 'answer spoken');
    const paragraph = el('p');
    answer.append(paragraph);
    const status = el('div', 'voice-status');
    const stop = el('button', 'link-button', 'Stop speaking');
    stop.type = 'button';
    stop.hidden = true;
    stop.addEventListener('click', stopSpeaking);
    status.append(stop);
    reply.append(answer, status, apiLog(turn));
    turn.root.insertBefore(reply, turn.think);
    stopControl = stop;
    turn.spoken = paragraph;
    return paragraph;
  }

  // ---- API events log: what the avatar API sent, with timings (for testing) ----

  function apiLog(turn) {
    const details = el('details', 'api-events');
    const summary = el('summary', null, 'API events');
    const list = el('ol', 'api-event-list');
    details.append(summary, list);
    turn.apiLog = { summary, list, first: null };
    logApiEvent(turn, 'request', `POST /api/avatar/sessions/…/ask  ${JSON.stringify({ text: turn.question })}`);
    return details;
  }

  function seconds(turn) {
    return ((performance.now() - turn.started) / 1000).toFixed(1);
  }

  function logApiEvent(turn, name, detail) {
    if (!turn.apiLog) return;
    const row = el('li', `api-event is-${name}`);
    row.append(el('span', 'api-time', `${seconds(turn)} s`), el('span', 'api-name', name));
    if (detail) row.append(el('span', 'api-detail', detail));
    turn.apiLog.list.append(row);
  }

  function summariseApiLog(turn, data) {
    if (!turn.apiLog) return;
    const parts = ['API events'];
    if (turn.apiLog.first != null) parts.push(`first sentence ${turn.apiLog.first} s`);
    parts.push(`done ${seconds(turn)} s`);
    if (data && data.specialist) parts.push('specialist used');
    turn.apiLog.summary.textContent = parts.join(' · ');
  }

  function handleVoiceEvent(name, data, turn, text) {
    if (name !== 'status') voiceAnswer(turn);
    if (name === 'sentence' && turn.apiLog.first == null) turn.apiLog.first = seconds(turn);
    logApiEvent(turn, name, name === 'sentence' ? data.text : JSON.stringify(data));
    switch (name) {
      case 'status':
        turn.think.hidden = false;
        speak(HOLDING_LINE);
        break;
      case 'specialist':
        turn.think.hidden = false;
        setThinkingLabel(turn, 'A ZS specialist agent is taking a deeper look. This takes about two minutes');
        speak(SPECIALIST_LINE);
        break;
      case 'sentence': {
        turn.think.hidden = true;
        const sentence = el('span', 'sentence', data.text);
        const paragraph = voiceAnswer(turn);
        if (paragraph.childNodes.length) paragraph.append(' ');
        paragraph.append(sentence);
        speak(data.text, sentence);
        break;
      }
      case 'done':
        turn.think.hidden = true;
        if (!turn.spoken.childNodes.length) turn.spoken.closest('.answer').hidden = true;
        summariseApiLog(turn, data);
        break;
      case 'error':
        turn.think.hidden = true;
        if (!turn.spoken.childNodes.length) turn.spoken.closest('.answer').hidden = true;
        summariseApiLog(turn, null);
        addNotice(turn, data.message, () => retry(turn, text));
        speak(SORRY_LINE);
        break;
      default:
        break;
    }
  }

  async function readEvents(body, onEvent) {
    const reader = body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let end;
      while ((end = buffer.indexOf('\n\n')) !== -1) {
        const block = buffer.slice(0, end);
        buffer = buffer.slice(end + 2);
        const lines = block.split('\n');
        const named = lines.find((line) => line.startsWith('event:'));
        const data = lines
          .filter((line) => line.startsWith('data:'))
          .map((line) => line.slice(5).trimStart())
          .join('\n');
        if (!data) continue; // keep-alive comments have no data
        try {
          onEvent(JSON.parse(data), named ? named.slice(6).trim() : 'message');
        } catch (err) {
          console.error('Could not read a server event', err);
        }
      }
    }
  }

  function handleEvent(event, turn, text) {
    switch (event.type) {
      case 'thinking':
        turn.think.hidden = false;
        break;
      case 'answer':
        appendAnswer(turn, event);
        break;
      case 'done':
        turn.think.hidden = true;
        break;
      case 'ended': {
        turn.think.hidden = true;
        ended = true;
        const notice = el('p', 'notice', 'The assistant ended this conversation.');
        const again = el('button', 'link-button', 'Start a new conversation');
        again.type = 'button';
        again.addEventListener('click', begin);
        notice.append(again);
        turn.root.insertBefore(notice, turn.think);
        break;
      }
      case 'error':
        turn.think.hidden = true;
        addNotice(turn, event.message, () => retry(turn, text));
        break;
      default:
        break;
    }
  }

  function retry(turn, text) {
    turn.root.remove();
    submit(text);
  }

  async function submit(raw) {
    const text = raw.trim();
    if (!text || busy || !sessionId || ended) return;

    log.querySelectorAll('.suggestions').forEach((n) => n.remove());
    input.value = '';
    autosize();
    stopSpeaking();

    const turn = addTurn(text);
    turn.think.hidden = false;
    turn.root.scrollIntoView({ block: 'start', behavior: behavior() });
    busy = true;
    updateControls();

    const voiceTurn = voiceOn;
    if (voiceTurn) {
      turn.question = text;
      turn.started = performance.now();
      voiceAnswer(turn); // creates the answer area and the API events log
    }
    try {
      const res = voiceTurn
        ? await fetch(api(`/api/avatar/sessions/${encodeURIComponent(sessionId)}/ask`), {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text }),
        })
        : await fetch(api('/api/chat/message'), {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ session_id: sessionId, text }),
        });

      if (res.status === 404) {
        // The server forgot this conversation (timeout or restart). Start a new one
        // and put the question back so nothing is lost.
        turn.root.remove();
        await startSession();
        const note = addTurn(null);
        note.root.insertBefore(
          el('p', 'notice', 'This conversation timed out, so a new one was started. Send your question again.'),
          note.think,
        );
        input.value = text;
        autosize();
      } else if (!res.ok) {
        const detail = await readDetail(res);
        if (voiceTurn) {
          logApiEvent(turn, 'error', `HTTP ${res.status} ${detail}`);
          turn.spoken.closest('.answer').hidden = true;
          summariseApiLog(turn, null);
        }
        addNotice(turn, detail, () => retry(turn, text));
      } else {
        await readEvents(res.body, (event, name) => (voiceTurn
          ? handleVoiceEvent(name, event, turn, text)
          : handleEvent(event, turn, text)));
      }
    } catch (err) {
      // If the failed turn was already removed (expired-session path), show the notice in a fresh block.
      const target = turn.root.isConnected ? turn : addTurn(null);
      addNotice(
        target,
        'The connection dropped before the answer finished. Check your network, then try again.',
        () => retry(target, text),
      );
    } finally {
      turn.think.hidden = true;
      busy = false;
      updateControls();
    }
  }

  async function begin() {
    log.replaceChildren();
    sessionId = null;
    ended = false;
    updateControls();

    const intro = addTurn(null);
    intro.think.querySelector('span:last-child').textContent = 'Connecting to the assistant';
    intro.think.hidden = false;

    try {
      const data = await startSession();
      intro.think.hidden = true;
      appendAnswer(intro, {
        markdown: data.greeting || 'Ask a question about the knowledge base.',
        citations: [],
        suggestions: [],
      });
    } catch (err) {
      intro.think.hidden = true;
      const message = err instanceof TypeError ? 'The assistant could not be reached.' : err.message;
      addNotice(intro, message, begin);
    }
    updateControls();
  }

  // ---- wiring ------------------------------------------------------------------

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    submit(input.value);
  });

  input.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      form.requestSubmit();
    }
  });

  input.addEventListener('input', autosize);
  newButton.addEventListener('click', () => {
    if (busy) return;
    stopSpeaking();
    endVoiceSession();
    begin();
  });

  if (canSpeak) {
    voiceButton.hidden = false;
    voiceButton.addEventListener('click', () => {
      if (busy) return;
      if (recognition) recognition.abort();
      stopSpeaking();
      endVoiceSession();
      voiceOn = !voiceOn;
      voiceButton.setAttribute('aria-pressed', String(voiceOn));
      voiceButton.title = voiceOn ? 'Voice mode is on: answers are read aloud' : 'Turn on voice mode';
      tagline.textContent = voiceOn ? TAGLINE_VOICE : TAGLINE_TEXT;
      begin();
    });
  }

  if (Recognition) {
    micButton.hidden = false;
    micButton.setAttribute('aria-pressed', 'false');
    micButton.addEventListener('click', listen);
  }

  window.addEventListener('pagehide', () => {
    stopSpeaking();
    endVoiceSession();
  });

  begin();
})();
