/*
 * The machine pop-up, delete confirmation and "Discard your changes?" question
 * (_machine_dialogs.html), on the Settings page and the dashboard.
 *
 * On the Settings page, settings-forms.js sends the forms. Anywhere else this
 * script sends them itself: the server answers with the Settings page, and only
 * its messages and the machine data are read from it, so the person stays
 * where they were. Pages hear about a change through a "machines:changed" event.
 *
 * window.machineForms: openForm(dialog), closeOrAsk(dialog), openHost(section).
 */
(function () {
  'use strict';
  var data;
  function readData() { data = JSON.parse(document.getElementById('machine-data').textContent); }
  readData();
  document.addEventListener('settings:refreshed', readData);

  /* A pop-up opens with its first field ready to type in. On a phone that would
     cover it with the keyboard, so there it starts on its title instead. */
  function openForm(dialog) {
    var title = dialog.querySelector('h2');
    var phone = matchMedia('(width < 40rem)').matches;
    title.toggleAttribute('autofocus', phone);
    if (phone) title.tabIndex = -1; else title.removeAttribute('tabindex');
    dialog.querySelector('input:not([type="hidden"])').toggleAttribute('autofocus', !phone);
    dialog.returnValue = '';
    var error = dialog.querySelector('[data-form-error]');
    if (error) error.hidden = true;
    dialog.showModal();
    dialog.dataset.snapshot = snapshot(dialog);
  }

  /* ---- a pop-up with edits asks before Escape or a tap outside throws them away ---- */
  function snapshot(dialog) {
    return JSON.stringify(Array.from(new FormData(dialog.querySelector('form'))));
  }
  function edited(dialog) {
    return dialog.classList.contains('form-dialog') && dialog.dataset.snapshot !== undefined &&
      snapshot(dialog) !== dialog.dataset.snapshot;
  }
  var discardDialog = document.getElementById('discard-dialog');
  var askingFor = null;
  function closeOrAsk(dialog) {
    if (!edited(dialog)) { dialog.close('cancel'); return; }
    askingFor = dialog;
    discardDialog.showModal();
  }
  document.getElementById('discard-keep').addEventListener('click', function () { discardDialog.close(); });
  document.getElementById('discard-yes').addEventListener('click', function () {
    var dialog = askingFor;
    discardDialog.close();
    if (dialog) dialog.close('discard');
  });
  discardDialog.addEventListener('close', function () {
    var dialog = askingFor;
    askingFor = null;
    if (dialog && dialog.open) {
      var field = dialog.querySelector('input:not([type="hidden"])');
      if (field) field.focus({ preventScroll: true });
    }
  });
  document.querySelectorAll('dialog.form-dialog').forEach(function (d) {
    d.addEventListener('cancel', function (e) {
      if (!edited(d)) return;
      e.preventDefault();
      closeOrAsk(d);
    });
    /* Browsers may skip the cancel step on a second Escape in a row: open it again and ask. */
    d.addEventListener('close', function () {
      if (d.returnValue === '' && edited(d)) {
        d.showModal();
        closeOrAsk(d);
      }
      if (!d.open) delete d.dataset.snapshot;
    });
  });

  /* Clicking the dimmed background closes a dialog. */
  document.querySelectorAll('dialog.dialog').forEach(function (d) {
    d.addEventListener('click', function (e) { if (e.target === d) closeOrAsk(d); });
  });

  /* ---- machine dialog ---- */
  var hostDialog = document.getElementById('host-dialog');
  var hostForm = document.getElementById('host-form');
  var powerCut = document.getElementById('host-power-cut');
  var whenBack = document.getElementById('host-when-back');
  var hostMac = document.getElementById('host-mac');
  var powerCutHelp = {
    shutdown: 'Its UPS script shuts it down safely before the battery runs out.',
    keep: 'It stays on until the power comes back or the battery runs flat.'
  };
  var whenBackHelp = {
    wake: 'Sends it a wake-up signal over the network.',
    leave: 'It starts by itself, or you start it.'
  };
  var wolWarnings = {
    unsupported: "Its UPS script reports that this machine's network card doesn't support Wake-on-LAN.",
    unsure: "This MAC address belongs to a Raspberry Pi. Raspberry Pi boards don't usually support Wake-on-LAN.",
    off: "Its UPS script reports that Wake-on-LAN is turned off on this machine's network card."
  };
  /* Same order as machine_roles.wol_state. */
  function wolState(ip, mac) {
    var report = data.wolReports[ip];
    if (report === 'unsupported') return 'unsupported';
    if (data.noWakePrefixes.indexOf(macPrefix(mac)) !== -1) return 'unsure';
    if (report === 'off') return 'off';
    return null;
  }
  var hostSection = null;
  var delayUnit = document.getElementById('host-delay-unit');
  /* Same wording as machine_roles.delay_text. */
  function delayText(seconds) {
    var m = Math.floor(seconds / 60), s = seconds % 60;
    return m ? m + ' min' + (s ? ' ' + s + ' s' : '') : s + ' s';
  }
  function syncDelay(active, note) {
    var input = document.getElementById('host-delay');
    var seconds = uiChoice(delayUnit) === 'seconds';
    input.max = seconds ? 86400 : 1440;
    var value = parseInt(input.value, 10) || 0;
    /* Scripts before 4.6.0 only take whole minutes and round up (api.py). */
    var rounded = active && note.no_seconds && seconds && value % 60 !== 0;
    var warning = document.getElementById('host-delay-rounded');
    warning.hidden = !rounded;
    warning.querySelector('span').textContent = rounded
      ? 'Its UPS script (' + (note.version || 'an older version') + ') only takes whole minutes, so it will wait ' +
        delayText(Math.ceil(value / 60) * 60) + '. Update the script on this machine to use seconds.'
      : '';
  }
  function macPrefix(value) { return (value || '').replace(/[^0-9a-f]/gi, '').slice(0, 6).toUpperCase(); }
  function syncHostChoices() {
    var off = uiChoice(powerCut) === 'shutdown';
    var wake = uiChoice(whenBack) === 'wake';
    document.getElementById('host-power-cut-help').textContent = powerCutHelp[off ? 'shutdown' : 'keep'];
    document.getElementById('host-when-back-help').textContent = whenBackHelp[wake ? 'wake' : 'leave'];
    hostForm.querySelectorAll('[data-shutdown-only]').forEach(function (el) { el.hidden = !off; });
    /* A disabled field isn't sent, so a machine that keeps running saves no delay. */
    /* The delay stays editable under "Immediately"; the server ignores it then. */
    var after = document.getElementById('host-start-after').checked;
    document.getElementById('host-delay').disabled = !off;
    document.getElementById('host-test').disabled = !off;
    var note = (hostSection && data.machineNotes[hostSection]) || {};
    document.getElementById('host-old-script').hidden = off || !note.script_too_old;
    syncDelay(off && after, note);
    var ip = document.getElementById('host-ip').value.trim();
    var wol = wolState(ip, hostMac.value);
    var noWake = document.getElementById('host-no-wake');
    noWake.hidden = !wake || !wol;
    noWake.querySelector('span').textContent = wol ? wolWarnings[wol] : '';
    document.getElementById('host-sentinel').hidden = data.sentinelIps.indexOf(ip) === -1;
  }
  [powerCut, whenBack, delayUnit].forEach(function (el) { el.addEventListener('change', syncHostChoices); });
  ['host-start-now', 'host-start-after', 'host-delay'].forEach(function (id) {
    document.getElementById(id).addEventListener('input', syncHostChoices);
  });
  /* Changing the delay or its unit picks "After". */
  function pickAfter() {
    document.getElementById('host-start-after').checked = true;
    syncHostChoices();
  }
  document.getElementById('host-delay').addEventListener('focus', pickAfter);
  delayUnit.addEventListener('change', pickAfter);
  var hostFields = { NAME: 'host-name', IP: 'host-ip', MAC: 'host-mac', BROADCAST_IP: 'host-broadcast',
    SHUTDOWN_SOC: 'host-shutdown-soc', WOL_MIN_SOC: 'host-wol-min-soc', SHUTDOWN_VOLTAGE: 'host-shutdown-voltage',
    CRITICAL_VOLTAGE: 'host-critical-voltage', MIN_RUNTIME_MINUTES: 'host-min-runtime' };

  function openHost(section) {
    var h = section ? data.hosts[section] || {} : {};
    hostForm.reset();
    hostForm.action = section ? '/edit_wake_host/' + encodeURIComponent(section) : hostForm.dataset.add;
    Object.keys(hostFields).forEach(function (key) {
      var el = document.getElementById(hostFields[key]);
      if (el) el.value = h[key] || '';
    });
    var delay = h.SHUTDOWN_DELAY_MINUTES;
    var off = section ? (delay !== undefined && delay !== '') : true;
    uiChoice(powerCut, off ? 'shutdown' : 'keep');
    /* Same rule as machine_roles.delay_seconds. */
    var seconds = /^\d+$/.test(h.SHUTDOWN_DELAY_SECONDS || '') ? parseInt(h.SHUTDOWN_DELAY_SECONDS, 10)
      : (/^\d+$/.test(delay || '') ? parseInt(delay, 10) * 60 : 0);
    var inSeconds = seconds % 60 !== 0;
    document.getElementById(seconds > 0 ? 'host-start-after' : 'host-start-now').checked = true;
    uiChoice(delayUnit, inSeconds ? 'seconds' : 'minutes');
    document.getElementById('host-delay').value = seconds > 0 ? (inSeconds ? seconds : seconds / 60) : 1;
    /* A machine switched over from "keep running" joins test mode by default. */
    document.getElementById('host-test').checked = !off || h.IGNORE_SIMULATION !== 'true';
    uiChoice(whenBack, (h.AUTO_WOL || 'true') !== 'false' ? 'wake' : 'leave');
    hostSection = section;
    var source = document.getElementById('host-power-source');
    if (source) uiChoice(source, h.POWER_SOURCE || 'sentinel');
    document.getElementById('host-dialog-title').textContent = section ? 'Edit ' + (h.NAME || 'machine') : 'Add a machine';
    document.getElementById('host-submit').textContent = section ? 'Save changes' : 'Add machine';
    document.getElementById('host-broadcast').placeholder = data.broadcast;
    hostForm.querySelector('details.advanced').open = !!h.BROADCAST_IP;
    syncHostChoices();
    openForm(hostDialog);
    hostDialog.querySelector('section').scrollTop = 0;
  }

  document.getElementById('host-ip').addEventListener('input', syncHostChoices);

  /* Tidy MAC addresses as they are typed: 001132aabbcc -> 00:11:32:AA:BB:CC */
  document.getElementById('host-mac').addEventListener('input', function (e) {
    var hex = e.target.value.replace(/[^0-9a-f]/gi, '').slice(0, 12);
    e.target.value = (hex.match(/.{1,2}/g) || []).join(':').toUpperCase();
    syncHostChoices();
  });

  /* ---- delete confirmation ---- */
  var deleteDialog = document.getElementById('delete-dialog');

  document.addEventListener('click', function (e) {
    var el;
    if ((el = e.target.closest('[data-host-add]'))) openHost(null);
    else if ((el = e.target.closest('[data-host-edit]'))) openHost(el.dataset.hostEdit);
    else if ((el = e.target.closest('[data-delete]'))) {
      document.getElementById('delete-form').action = el.dataset.delete;
      document.getElementById('delete-title').textContent = 'Delete ' + el.dataset.deleteName + '?';
      document.getElementById('delete-text').textContent = el.dataset.deleteKind === 'machine'
        ? "It will no longer be woken after a power cut or shown on the dashboard. This can't be undone."
        : "This can't be undone.";
      deleteDialog.showModal();
    }
  });

  window.machineForms = { openForm: openForm, closeOrAsk: closeOrAsk, openHost: openHost };

  /* ---- saving, away from the Settings page ---- */
  if (document.getElementById('settings')) return;  // settings-forms.js sends them there

  function messagesIn(page) {
    return Array.prototype.map.call(page.querySelectorAll('#toaster .toast'), function (t) {
      var detail = t.querySelector('section p');
      return { kind: t.dataset.category, title: t.querySelector('section h2').textContent,
               text: detail ? detail.textContent : '' };
    });
  }

  /* An error about the machine pop-up shows inside it; anything else is a toast. */
  function report(form, messages) {
    var pop = form.closest('dialog');
    var slot = pop.querySelector('[data-form-error]');
    messages.forEach(function (m) {
      if (slot && pop.open && m.kind === 'error') {
        slot.querySelector('span').textContent = [m.title, m.text].filter(Boolean).join(' ');
        slot.hidden = false;
      } else {
        if (pop.open && m.kind === 'error') pop.close('failed');
        window.uiToast(m.kind, m.title, m.text);
      }
    });
  }

  function received(form, r, body) {
    if (r.status === 401) {
      return [{ kind: 'error', title: "You've been signed out, so that wasn't saved.", text: 'Reload the page to sign in again.' }];
    }
    if ((r.headers.get('Content-Type') || '').indexOf('json') !== -1) {
      return [{ kind: 'error', title: JSON.parse(body).message || "That didn't save. Please try again." }];
    }
    var page = new DOMParser().parseFromString(body, 'text/html');
    var fresh = page.getElementById('machine-data');
    if (!r.ok || !fresh) {
      return [{ kind: 'error', title: "That didn't save.", text: 'The server ran into a problem. Please try again.' }];
    }
    var messages = messagesIn(page);
    if (!messages.some(function (m) { return m.kind === 'error'; })) {
      document.getElementById('machine-data').textContent = fresh.textContent;
      readData();
      form.closest('dialog').close('saved');
      document.dispatchEvent(new CustomEvent('machines:changed', { detail: { form: form } }));
    }
    return messages;
  }

  var sending = false;
  document.addEventListener('submit', function (e) {
    var form = e.target;
    if (e.defaultPrevented || (form !== hostForm && form.id !== 'delete-form')) return;
    e.preventDefault();
    if (sending) return;
    sending = true;
    var pop = form.closest('dialog');
    var slot = pop.querySelector('[data-form-error]');
    if (slot) slot.hidden = true;
    var button = e.submitter;
    var label = button && button.innerHTML;
    if (button) {
      button.style.minWidth = button.offsetWidth + 'px';  // "Saving…" is shorter
      button.setAttribute('aria-busy', 'true');
      button.textContent = button.dataset.busy || 'Saving…';
    }
    pop.inert = true;
    fetch(form.getAttribute('action'), {
      method: 'POST', body: new URLSearchParams(new FormData(form)),
      headers: { 'X-Requested-With': 'fetch' }
    }).then(function (r) {
      return r.text().then(function (body) { return received(form, r, body); });
    }).catch(function (err) {
      console.error(err);
      return [{ kind: 'error', title: "That didn't save.", text: "The server didn't answer. Check it's running and try again." }];
    }).then(function (messages) {
      report(form, messages);
    }).finally(function () {
      sending = false;
      pop.inert = false;
      if (button) {
        button.removeAttribute('aria-busy');
        button.innerHTML = label;
        button.style.minWidth = '';
      }
    });
  });
})();
