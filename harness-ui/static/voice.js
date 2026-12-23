// Voice in the Mac app's chat: dictation into the message box and spoken replies. The audio work is native
// (macos/Voice.swift); in a plain browser there is no bridge and none of the controls appear.
"use strict";

window.Voice = (() => {
  const bridge = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.voice;
  const post = (m) => { if (bridge) bridge.postMessage(m); };
  const mic = $("chat-mic"), box = $("chat-text");
  let ready = false, canDictate = false;

  // ---- dictation: idle -> starting -> listening -> finishing -> idle ----
  let state = "idle", before = "", after = "", heard = "", sendAfter = false;

  function show(next, note) {
    state = next;
    const on = state !== "idle";
    mic.classList.toggle("on", state === "listening");
    mic.disabled = state === "finishing";
    mic.textContent = on ? "⏹" : "🎙️";
    mic.title = on ? "Stop dictation (⌘D)" : "Dictate (⌘D)";
    mic.style.setProperty("--level", 0);
    box.readOnly = on;   // typing would be overwritten by the next words
    $("voice-status").textContent = note || "";
    $("voice-status").classList.toggle("hidden", !note);
  }
  function put() {
    const gap = heard && before && !/\s$/.test(before) ? " " : "", gap2 = heard && after && !/^\s/.test(after) ? " " : "";
    const head = before + gap + heard;
    box.value = head + gap2 + after;
    box.setSelectionRange(head.length, head.length);
    box.scrollTop = after ? box.scrollTop : box.scrollHeight;
  }
  function toggle() {
    if (!ready || !canDictate) return;
    if (state === "starting" || state === "listening") {
      show("finishing", "Finishing…");
      return post({ cmd: "stop" });
    }
    if (state !== "idle") return;
    if (activeTab !== "chat") document.querySelector('#tabs [data-tab="chat"]').click();
    silence();
    before = box.value.slice(0, box.selectionStart); after = box.value.slice(box.selectionEnd); heard = ""; sendAfter = false;
    show("starting", "Starting…");
    box.focus();
    post({ cmd: "start", lang: $("v-lang").value });
  }
  // Send pressed while dictating: finish the last words first, then send. True when the send has to wait.
  function holdSend() {
    if (state === "idle") return false;
    sendAfter = true;
    if (state !== "finishing") { show("finishing", "Finishing…"); post({ cmd: "stop" }); }
    return true;
  }

  // ---- spoken replies ----
  // owner: the message being read. Its button is the stop button until it is quiet.
  // run numbers each reading, so a late "it stopped" about the previous one is not taken for this one.
  let owner = null, active = false, streaming = false, sampling = "", run = 0;
  const label = (btn, on) => { btn.textContent = on ? "⏹ Stop" : "🔊 Listen"; btn.title = on ? "Stop speaking (⌘.)" : "Read this reply aloud"; };
  function mark() {
    document.querySelectorAll(".speak-btn").forEach((b) => label(b, !!owner && b.closest(".msg") === owner && (active || streaming)));
    for (const l of ["en", "ru"]) $(`v-${l}-test`).textContent = sampling === l ? "⏹ Stop" : "▶ Test";
  }
  function silence() { run++; owner = null; active = streaming = false; sampling = ""; post({ cmd: "hush" }); mark(); }
  const say = (text) => { active = true; post({ cmd: "speak", text, run }); };
  function sample(l) {
    const stop = sampling === l;
    if (state !== "idle") return;
    silence();
    if (stop) return;
    sampling = l; active = true;
    post({ cmd: "sample", lang: l, run });
    mark();
  }

  // ---- settings ----
  let save;
  // Only natural voices. Without one, English is left with the Mac's system voice and Russian with the basic voice.
  function fillVoices(voices, chosen) {
    const region = new Intl.DisplayNames(["en"], { type: "region" });
    for (const l of ["en", "ru"]) {
      const sel = $("v-" + l), want = chosen ? chosen[l] : sel.value, mine = voices.filter((x) => x.lang.startsWith(l));
      const options = [];
      if (mine.length) options.push(new Option("Automatic (best installed)", ""));
      else if (l === "ru") options.push(new Option("Basic voice (no natural one installed)", ""));
      if (l === "en") options.push(new Option("Mac's system voice (can be Siri)", "system"));
      for (const v of mine) {
        // System names can already carry the quality: "Ava (Premium)".
        const note = [l === "en" ? region.of(v.lang.split("-")[1]) : "", v.quality].filter(Boolean).join(", ");
        options.push(new Option(`${v.name.replace(/ \(.*$/, "")} (${note})`, v.id));
      }
      sel.replaceChildren(...options);
      sel.value = want;
      if (sel.selectedIndex < 0) { sel.selectedIndex = 0; save(); }   // a voice that is gone or no longer offered
    }
  }
  function showSpeed() { const n = +$("v-speed").value; $("v-speed-out").textContent = n ? (n > 0 ? "+" : "−") + Math.abs(n) : "normal"; }

  function addButton(div, text) {
    if (!bridge || !text || !text.trim()) return;
    const b = document.createElement("button");
    b.className = "speak-btn"; label(b, false);
    b.onclick = () => {
      if (owner === div && (active || streaming)) return silence();
      if (state !== "idle") return;
      silence();
      owner = div;
      SpeechText.reader(say).end(text);
      if (!active) toast("Nothing to read aloud: the reply is only code or tables.");
      mark();
    };
    div.append(b);
    mark();
  }
  // Reads a reply while it streams. Returns null when auto-speak is off.
  function follow(div) {
    if (!bridge || !$("v-auto").checked) return null;
    silence();
    owner = div; streaming = true;
    const r = SpeechText.reader((t) => { if (owner === div && state === "idle") say(t); });
    return {
      feed: r.feed,
      end(text, stopped) {
        if (owner !== div) return;
        if (stopped) return silence();
        r.end(text); streaming = false; mark();
      },
    };
  }

  window.onVoice = (e) => {
    if (e.type === "ready") {
      ready = true; canDictate = e.dictation;
      mic.classList.toggle("hidden", !canDictate);
      $("voice-card").classList.remove("hidden");
      $("v-lang").value = e.lang; $("v-auto").checked = e.auto; $("v-speed").value = e.speed;
      fillVoices(e.voices, e); showSpeed();
    } else if (e.type === "voices") {
      fillVoices(e.voices);
    } else if (e.type === "speaking") {
      if (e.run !== run) return;
      active = e.active;
      if (!active) { sampling = ""; if (!streaming) owner = null; }
      mark();
    } else if (state === "idle") {
      return;   // late event from a dictation that already ended
    } else if (e.type === "state" && state !== "finishing") {
      if (e.state === "listening") show("listening", "Listening… ⌘D to stop, Enter to send");
      else show("starting", e.state === "downloading" ? "Downloading Apple's speech model for this language (once)…" : "Starting…");
    } else if (e.type === "level") {
      mic.style.setProperty("--level", e.level.toFixed(2));
    } else if (e.type === "text") {
      heard = e.text; put();
    } else if (e.type === "done") {
      heard = e.text; put(); show("idle");
      const go = sendAfter; sendAfter = false;
      if (go) send();
    } else if (e.type === "error") {
      sendAfter = false; show("idle"); toast("Dictation: " + e.message, true);
    }
  };

  mic.onclick = toggle;
  save = () => post({ cmd: "prefs", lang: $("v-lang").value, auto: $("v-auto").checked,
    en: $("v-en").value, ru: $("v-ru").value, speed: +$("v-speed").value });
  for (const id of ["v-lang", "v-en", "v-ru", "v-speed"]) $(id).onchange = save;
  $("v-speed").oninput = showSpeed;
  $("v-en-test").onclick = () => sample("en");
  $("v-ru-test").onclick = () => sample("ru");
  document.querySelector('#tabs [data-tab="settings"]').addEventListener("click", () => post({ cmd: "voices" }));   // newly downloaded ones
  $("v-auto").onchange = () => { save(); if (!$("v-auto").checked) silence(); };
  post({ cmd: "init" });
  return { toggle, silence, holdSend, addButton, follow };
})();
