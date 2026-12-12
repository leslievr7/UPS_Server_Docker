/*
 * Saving and unsaved edits on the Settings page.
 *
 * Every tab is part of one page. Saving used to reload that page, which wiped
 * whatever was still unsaved on the other tabs. Now:
 *
 * - Forms marked data-in-place are sent in the background. The server answers
 *   with the page it would have reloaded; only the saved form and the
 *   data-refresh regions (the lists) are copied out of it, so edits on other
 *   tabs stay where they are. If the server turns a save down, the form keeps
 *   what was typed.
 * - Forms marked data-guard="Tab name" are watched: a dot marks their tab while
 *   they have unsaved edits, and leaving the page asks first.
 *
 * Without this script the forms still work; they just reload the page.
 */
(function () {
  'use strict';

  var forms = Array.prototype.slice.call(document.querySelectorAll('form[data-guard]'));
  var dialog = document.getElementById('unsaved-dialog');
  var text = document.getElementById('unsaved-text');
  var keep = document.getElementById('unsaved-keep');
  var discard = document.getElementById('unsaved-discard');
  var saveFirst = document.getElementById('unsaved-save');
  var leaving = false;   // true once the page is meant to go away
  var sending = false;   // one save at a time
  var proceed = null;    // where the person was going when the dialog opened

  /* ---- what has changed since it was saved ---- */

  /* A dropdown made with ui.select; its value lives in a hidden input. */
  function dropdown(el) { return el.type === 'hidden' ? el.closest('div.select') : null; }

  function isToggle(el) { return el.type === 'checkbox' || el.type === 'radio'; }

  /* The value the server sent. Not simply the value now: browsers put typed
     text back after a reload, and that text is still unsaved. */
  function savedValue(el) {
    if (isToggle(el)) return String(el.defaultChecked);
    var select = dropdown(el);
    if (select) return select.querySelector('[role="option"][aria-selected="true"]').dataset.value;
    if (el.tagName === 'TEXTAREA') return el.defaultValue;
    /* Browsers tidy some values (a number field drops letters), so tidy the
       server's value the same way before comparing. */
    var probe = document.createElement('input');
    probe.type = el.type;
    probe.value = el.defaultValue;
    return probe.value;
  }

  function valueNow(el) { return isToggle(el) ? String(el.checked) : el.value; }

  /* Must run before Basecoat starts on the form's dropdowns, while they still
     show the saved choice. */
  function readSaved(form) {
    return Array.prototype.filter.call(form.elements, function (el) {
      return el.name && el.name !== 'csrf_token';
    }).map(function (el) { return { el: el, saved: savedValue(el) }; });
  }
  var watched = forms.map(readSaved);

  function isDirty(form) {
    return watched[forms.indexOf(form)].some(function (f) { return valueNow(f.el) !== f.saved; });
  }
  function dirtyForms() { return forms.filter(isDirty); }

  function panelOf(form) { return form.closest('[role="tabpanel"]'); }
  function tabOf(form) { return document.getElementById(panelOf(form).getAttribute('aria-labelledby')); }
  function openTab(form) { if (panelOf(form).hidden) tabOf(form).click(); }

  function show(form) {
    var dirty = isDirty(form);
    form.toggleAttribute('data-dirty', dirty);
    form.querySelectorAll('[data-unsaved]').forEach(function (el) { el.hidden = !dirty; });
    /* aria-disabled, not disabled: after saving or undoing, the keyboard focus
       stays on this button instead of being lost. The submit handler below
       ignores it. */
    form.querySelector('button[type="submit"]:not([form])').setAttribute('aria-disabled', String(!dirty));
    form.querySelectorAll('[data-no-edits]').forEach(function (el) { el.hidden = dirty; });
    tabOf(form).querySelector('.tab-unsaved').hidden = !dirty;
    markEnd();
  }

  /* On a phone the test button sits in the Save bar while that's stuck to the
     bottom of the window, and below it once the end of the form is in view
     (app.css). */
  function markEnd() {
    forms.forEach(function (form) {
      form.toggleAttribute('data-end', form.getBoundingClientRect().bottom <= window.innerHeight + 1);
    });
  }
  window.addEventListener('scroll', markEnd, { passive: true });
  window.addEventListener('resize', markEnd);
  document.getElementById('settings').addEventListener('click', function () { requestAnimationFrame(markEnd); });

  function onEdit(e) {
    var form = e.target.closest('form[data-guard]');
    if (!form) return;
    leaving = false;
    show(form);
  }
  document.addEventListener('input', onEdit);
  document.addEventListener('change', onEdit);

  /* Also after the browser's Back button, which can bring typed text back. */
  window.addEventListener('pageshow', function () {
    leaving = false;
    forms.forEach(show);
  });
  forms.forEach(show);

  /* ---- "Undo changes" ---- */
  function undo(form) {
    form.reset();
    watched[forms.indexOf(form)].forEach(function (f) {
      var select = dropdown(f.el);
      if (select) window.uiChoice(select, f.saved);
      /* Let the page react, e.g. show or hide the battery settings. */
      else if (isToggle(f.el)) f.el.dispatchEvent(new Event('change', { bubbles: true }));
    });
    show(form);
  }
  document.addEventListener('click', function (e) {
    var button = e.target.closest('[data-undo]');
    if (!button) return;
    var form = button.form;
    undo(form);
    form.querySelector('button[type="submit"]').focus();  // the Undo button just went away
  });

  /* ---- saving without reloading the page ---- */

  function clearMessages(form) {
    document.querySelectorAll('#toaster .toast').forEach(function (t) {
      if (t.close) t.close(); else t.remove();
    });
    var pop = form.closest('dialog');
    var slot = pop && pop.querySelector('[data-form-error]');
    if (slot) slot.hidden = true;
  }

  /* An error about an open pop-up shows inside it; a toast would be behind it. */
  function showMessages(form, messages) {
    var pop = form.closest('dialog[open]');
    var slot = pop && pop.querySelector('[data-form-error]');
    messages.forEach(function (m) {
      if (slot && m.kind === 'error') {
        slot.querySelector('span').textContent = [m.title, m.text].filter(Boolean).join(' ');
        slot.hidden = false;
      } else {
        if (pop && m.kind === 'error') pop.close();
        window.uiToast(m.kind, m.title, m.text);
      }
    });
  }

  function failed(form, title, detail) {
    showMessages(form, [{ kind: 'error', title: title, text: detail }]);
    return false;
  }

  function messagesIn(page) {
    return Array.prototype.map.call(page.querySelectorAll('#toaster .toast'), function (t) {
      var detail = t.querySelector('section p');
      return { kind: t.dataset.category, title: t.querySelector('section h2').textContent,
               text: detail ? detail.textContent : '' };
    });
  }

  function swap(live, fresh) { live.replaceChildren.apply(live, Array.prototype.slice.call(fresh.childNodes)); }

  /* How to find the same button again after its list has been redrawn. */
  var BUTTON_KEYS = ['data-host-edit', 'data-schedule-edit', 'data-host-add', 'data-schedule-add'];
  function sameButton(region, button) {
    var found = null;
    BUTTON_KEYS.forEach(function (key) {
      if (button.hasAttribute(key)) found = region.querySelector('[' + key + '="' + CSS.escape(button.getAttribute(key)) + '"]');
    });
    return found || region.querySelector('button');
  }

  /* Copy what the save changed out of the page the server sent back. */
  function refresh(form, page) {
    var focused = document.activeElement;
    document.querySelectorAll('[data-refresh]').forEach(function (region) {
      var fresh = page.getElementById(region.id);
      if (!fresh) return;
      var button = region.contains(focused) ? focused : null;
      swap(region, fresh);
      if (button) {
        var again = sameButton(region, button);
        if (again) again.focus({ preventScroll: true });
      }
    });
    if (form.dataset.guard) {
      swap(form, page.querySelector('form[data-guard="' + form.dataset.guard + '"]'));
      watched[forms.indexOf(form)] = readSaved(form);
      show(form);
    } else if (!form.closest('dialog')) {
      form.reset();
    }
    /* Changing the password starts a new session, with a new token. */
    var token = page.querySelector('meta[name="csrf-token"]').content;
    document.querySelector('meta[name="csrf-token"]').content = token;
    document.querySelectorAll('input[name="csrf_token"]').forEach(function (el) { el.value = token; });
    document.dispatchEvent(new CustomEvent('settings:refreshed'));
  }

  function received(form, r, body) {
    if (r.status === 401) {
      return failed(form, "You've been signed out, so that wasn't saved.", 'Reload the page to sign in again.');
    }
    if ((r.headers.get('Content-Type') || '').indexOf('json') !== -1) {
      return failed(form, JSON.parse(body).message || "That didn't save. Please try again.");
    }
    var page = new DOMParser().parseFromString(body, 'text/html');
    if (!r.ok || !page.getElementById('settings')) {
      return failed(form, "That didn't save.", 'The server ran into a problem. Please try again.');
    }
    var messages = messagesIn(page);
    var accepted = !messages.some(function (m) { return m.kind === 'error'; });
    if (accepted) {
      var pop = form.closest('dialog[open]');
      if (pop) pop.close('saved');
      refresh(form, page);
    }
    showMessages(form, messages);
    return accepted;
  }

  /* Resolves to true if the server accepted it. */
  function send(form, button, keepMessages) {
    if (sending) return Promise.resolve(false);
    sending = true;
    if (!keepMessages) clearMessages(form);
    /* getAttribute: a field called "action" hides the form's own property. */
    var request = fetch(form.getAttribute('action'), {
      method: 'POST', body: new URLSearchParams(new FormData(form)),
      headers: { 'X-Requested-With': 'fetch' }
    });
    var held = form.closest('dialog') || form;   // no typing into it meanwhile
    var label = button && button.innerHTML;
    held.inert = true;
    if (button) {
      button.style.minWidth = button.offsetWidth + 'px';  // "Saving…" is shorter
      button.setAttribute('aria-busy', 'true');
      button.textContent = button.dataset.busy || 'Saving…';
    }
    return request.then(function (r) {
      return r.text().then(function (body) { return received(form, r, body); });
    }).catch(function (e) {
      console.error(e);
      return failed(form, "That didn't save.", "The server didn't answer. Check it's running and try again.");
    }).finally(function () {
      sending = false;
      held.inert = false;
      if (button) {
        button.removeAttribute('aria-busy');
        button.innerHTML = label;
        button.style.minWidth = '';
      }
      forms.forEach(show);  // the restored label may be out of date
      if (document.activeElement === document.body) {  // the pressed button was held or redrawn
        var back = button && button.isConnected ? button : form.querySelector('button[type="submit"]');
        if (back) back.focus({ preventScroll: true });
      }
    });
  }

  /* A test uses the saved settings, so save the edits first. */
  function saveThenTest(owner, test, button) {
    if (!owner.reportValidity()) return;
    send(owner, button).then(function (saved) {
      var again = owner.querySelector('button[form="' + test.id + '"]');  // the form was redrawn
      if (saved && again) send(test, again, true);
    });
  }

  document.addEventListener('submit', function (e) {
    var form = e.target;
    if (e.defaultPrevented) return;
    if (form.hasAttribute('data-in-place')) {
      e.preventDefault();
      if (form.dataset.guard && !isDirty(form)) return;  // nothing to save
      var owner = e.submitter && e.submitter.closest('form[data-guard]');
      if (owner && owner !== form && isDirty(owner)) saveThenTest(owner, form, e.submitter);
      else send(form, e.submitter);
      return;
    }
    var lost = dirtyForms();
    if (!lost.length) { leaving = true; return; }
    e.preventDefault();
    ask(lost, function () { form.submit(); });
  });

  /* ---- asking before the page goes away ---- */

  function names(list) {
    var labels = list.map(function (f) { return f.dataset.guard; });
    var last = labels.pop();
    return labels.length ? labels.join(', ') + ' and ' + last : last;
  }

  function ask(lost, action) {
    text.textContent = 'You have unsaved changes in ' + names(lost) + '.';
    proceed = action;
    dialog.showModal();
    saveFirst.focus();
  }

  function leave(action) {
    leaving = true;
    dialog.close();
    action();
  }

  dialog.addEventListener('close', function () { proceed = null; });

  keep.addEventListener('click', function () {
    dialog.close();
    var lost = dirtyForms();
    if (lost.length && lost.every(function (f) { return panelOf(f).hidden; })) openTab(lost[0]);
  });

  discard.addEventListener('click', function () { leave(proceed); });

  saveFirst.addEventListener('click', function () {
    var action = proceed;
    var lost = dirtyForms();
    var wrong = lost.filter(function (f) { return !f.checkValidity(); })[0];
    if (wrong) {
      dialog.close();
      openTab(wrong);
      wrong.reportValidity();
      return;
    }
    dialog.inert = true;
    saveFirst.textContent = 'Saving…';
    /* One after another, stopping at the first the server turns down. */
    lost.reduce(function (before, form) {
      return before.then(function (stopped) {
        if (stopped) return stopped;
        return send(form).then(function (ok) { return ok ? null : form; });
      });
    }, Promise.resolve(null)).then(function (stopped) {
      dialog.inert = false;
      saveFirst.textContent = 'Save and leave';
      if (!stopped) { leave(action); return; }
      dialog.close();
      openTab(stopped);
    });
  });

  document.addEventListener('click', function (e) {
    if (e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    var a = e.target.closest('a[href]');
    if (!a || (a.target && a.target !== '_self') || !/^https?:$/.test(a.protocol)) return;
    if (a.hash && a.href.split('#')[0] === location.href.split('#')[0]) return;  // same page
    var lost = dirtyForms();
    if (!lost.length) return;
    e.preventDefault();
    ask(lost, function () { location.href = a.href; });
  });

  /* Forms with nothing saved to compare against (the password form): the
     button stays greyed out until every required field has something in it,
     like Save on the other tabs until there's an edit. */
  function readyCheck() {
    document.querySelectorAll('form[data-needs-input]').forEach(function (form) {
      var empty = Array.prototype.some.call(form.querySelectorAll('[required]'), function (el) {
        return !el.value;
      });
      form.querySelector('button[type="submit"]').setAttribute('aria-disabled', String(empty));
    });
  }
  document.addEventListener('input', readyCheck);
  document.addEventListener('reset', function () { setTimeout(readyCheck); });
  document.addEventListener('settings:refreshed', readyCheck);
  readyCheck();

  /* Closing the tab, reloading or going back. Browsers only allow their own
     wording here. */
  window.addEventListener('beforeunload', function (e) {
    if (leaving || !dirtyForms().length) return;
    e.preventDefault();
    e.returnValue = '';
  });
})();
