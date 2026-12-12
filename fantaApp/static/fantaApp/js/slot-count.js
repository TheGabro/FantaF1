/* FantaF1 — quanti piloti sono scelti in ogni gruppo di tendine (#380).
   Ogni <span data-slot-count="NOME"> conta le <select name="NOME"> con un valore. */
(function () {
  'use strict';

  var counters = Array.prototype.slice.call(document.querySelectorAll('[data-slot-count]'));
  if (!counters.length) return;

  function refresh() {
    counters.forEach(function (counter) {
      var selects = document.querySelectorAll('select[name="' + counter.dataset.slotCount + '"]');
      var filled = Array.prototype.filter.call(selects, function (s) { return s.value; }).length;
      counter.textContent = String(filled);
    });
  }

  document.addEventListener('change', function (event) {
    if (event.target.matches && event.target.matches('select')) refresh();
  });
  refresh();
})();
