/* FantaF1 — quanti piloti sono scelti in ogni gruppo di tendine (#380) e,
   all'invio, quanti ne mancano (#390).
   Ogni <span data-slot-count="NOME"> conta le <select name="NOME"> con un valore.
   Con tendine vuote l'invio si ferma: ogni tendina vuota ha aria-invalid, il
   <p data-slot-missing="NOME"> del gruppo dice quanti piloti mancano e il
   <p data-slot-summary> li riassume per turno (data-slot-round). Da lì la
   segnalazione segue le scelte e sparisce col gruppo completo. Senza
   JavaScript resta la validazione del browser, poi quella della view. */
(function () {
  'use strict';

  var slice = Array.prototype.slice;
  var counters = slice.call(document.querySelectorAll('[data-slot-count]'));
  if (!counters.length) return;

  var notes = slice.call(document.querySelectorAll('[data-slot-missing]'));
  var summary = document.querySelector('[data-slot-summary]');
  var form = counters[0].closest('form');
  // Dopo un salvataggio incompleto la view manda la pagina già segnata
  var checking = !!document.querySelector('select[aria-invalid="true"]');

  function selectsNamed(name) {
    return slice.call(document.querySelectorAll('select[name="' + name + '"]'));
  }

  function empty(select) { return !select.value; }

  /* Aggiorna contatori e segnalazioni; torna quante tendine sono vuote. */
  function refresh() {
    counters.forEach(function (counter) {
      var selects = selectsNamed(counter.dataset.slotCount);
      counter.textContent = String(selects.length - selects.filter(empty).length);
    });
    if (!checking) return 0;

    var total = 0;
    var parts = [];
    notes.forEach(function (note) {
      var selects = selectsNamed(note.dataset.slotMissing);
      var gap = selects.filter(empty).length;
      selects.forEach(function (select) {
        if (empty(select)) select.setAttribute('aria-invalid', 'true');
        else select.removeAttribute('aria-invalid');
      });
      note.hidden = !gap;
      note.textContent = !gap ? '' : gap === 1 ? 'Manca 1 pilota' : 'Mancano ' + gap + ' piloti';
      if (gap) parts.push(gap + ' nel ' + note.dataset.slotRound);
      total += gap;
    });
    if (summary) {
      summary.hidden = !parts.length;
      summary.textContent = parts.length ? 'Piloti mancanti: ' + parts.join(', ') + '.' : '';
    }
    return total;
  }

  document.addEventListener('change', function (event) {
    if (event.target.matches && event.target.matches('select')) refresh();
  });

  if (form) {
    // Il browser segnalerebbe solo la prima tendina vuota: ci pensa lo script
    form.noValidate = true;
    form.addEventListener('submit', function (event) {
      checking = true;
      if (!refresh()) return;
      event.preventDefault();
      var first = form.querySelector('select[aria-invalid="true"]');
      if (first) first.focus();
    });
  }
  refresh();
})();
