/* FantaF1 — selezione piloti per Sprint e Gran Premio, dalla griglia di
   partenza (#182, #183).
   Config via data-attribute su #race-choice-layout:
   - data-max-drivers: numero esatto di piloti da selezionare (1 sprint, 2 GP)
   - data-has-pupillo: "true" se la gara prevede il pupillo (solo GP)
   - data-qualifying-bonus-credit-discount: sconto crediti da pronostico qualifica
   - data-spendable-credit: crediti spendibili (per evidenziare lo sforamento)
   - data-balance: saldo reale, prenotazioni sulle altre gare comprese (#341)
   - data-last-outbrake-available: "true" se l'ultima staccata è ancora da usare
   - data-locked: "true" se il giocatore non può più scegliere le gare (#342):
     griglia, stellina del pupillo e «Salva» restano spenti
   Se la scelta porta il saldo sotto zero (ultima staccata, #341) il salvataggio
   chiede conferma con il dialog di confirm-submit.js.
   Ogni casella della griglia ([data-driver-row]) espone i dati in data-driver-*
   (vedi _start_grid.html): il bottone è la casella intera. Nel GP, raggiunti i
   2 piloti, le altre caselle si spengono; la stellina [data-set-pupillo]
   compare su ogni pilota scelto, già dal primo (#359). Nella Sprint un clic su
   un altro pilota sostituisce la scelta.
   Il riquadro mostra disponibili, costi, sconti, totale e rimanenti (#355). */
(function () {
  'use strict';

  var layout = document.getElementById('race-choice-layout');
  if (!layout) return;

  var maxDrivers = Number(layout.dataset.maxDrivers || 1);
  var hasPupillo = layout.dataset.hasPupillo === 'true';
  var bonusDiscount = Number(layout.dataset.qualifyingBonusCreditDiscount || 0);
  var spendableCredit = Number(layout.dataset.spendableCredit || 0);
  var balance = Number(layout.dataset.balance || 0);
  var lastOutbrakeAvailable = layout.dataset.lastOutbrakeAvailable === 'true';
  var locked = layout.dataset.locked === 'true';
  var form = layout.closest('form');

  var rows = Array.prototype.slice.call(document.querySelectorAll('[data-driver-row]'));
  var inputsBox = document.getElementById('selected-drivers-inputs');
  var listBox = document.getElementById('selected-drivers-list');
  var totalEl = document.getElementById('selected-total-cost');
  var driversCostEl = document.getElementById('selected-drivers-cost');
  var pupilloDiscountEl = document.getElementById('selected-pupillo-discount');
  var pupilloDiscountRow = document.getElementById('selected-pupillo-discount-row');
  var remainingEl = document.getElementById('selected-remaining-credit');
  var pupilloInput = document.getElementById('pupillo-driver-input');
  var saveButton = document.getElementById('save-selection-button');
  var overBudgetNote = document.getElementById('over-budget-note');
  var lastOutbrakeNote = document.getElementById('last-outbrake-note');
  var pupilloNote = document.getElementById('pupillo-note');

  if (!rows.length || !inputsBox || !listBox || !totalEl) return;

  var selectedIds = Array.prototype.slice
    .call(inputsBox.querySelectorAll('input[name="drivers"]'))
    .map(function (input) { return String(input.value); });

  function isSelected(id) { return selectedIds.indexOf(String(id)) !== -1; }
  function pupilloId() { return pupilloInput && pupilloInput.value ? String(pupilloInput.value) : ''; }
  function rowById(id) {
    return rows.filter(function (r) { return r.dataset.driverId === String(id); })[0] || null;
  }

  function renderHiddenInputs() {
    inputsBox.innerHTML = selectedIds
      .map(function (id) { return '<input type="hidden" name="drivers" value="' + id + '">'; })
      .join('');
  }

  function selectedCardHtml(row, index) {
    var d = row.dataset;
    var isPup = hasPupillo && pupilloId() === String(d.driverId);
    /* Prezzo pieno: lo sconto pupillo è mostrato nel riepilogo */
    var cost = Number(d.driverCost || 0);

    var action = '';
    if (hasPupillo && isPup) {
      action = '<p class="mt-2 text-sm font-bold text-accent">★ Pupillo ×' + (Number(d.driverPreviousPupilloStreak || 0) + 1) + '</p>';
    } else if (hasPupillo && !locked) {
      action = '<button type="button" data-set-pupillo="' + d.driverId + '" class="btn-secondary mt-2 !px-3 !py-1 text-sm">Imposta come pupillo</button>';
    }

    return (
      '<div class="team-' + (d.driverTeamSlug || '') + ' rounded-lg border p-3 ' +
        (isPup ? 'border-accent/60 bg-accent-soft/40' : 'border-line bg-surface') + '">' +
        '<div class="flex items-start justify-between gap-3">' +
          '<div class="min-w-0">' +
            '<p class="text-[11px] uppercase tracking-wide text-muted">Pilota ' + (index + 1) + '</p>' +
            '<p class="team-chip truncate">' + d.driverName + '</p>' +
            '<p class="note mt-0.5">' + d.driverTeam + ' · P' + d.driverGrid + '</p>' +
          '</div>' +
          '<p class="shrink-0 font-black">' + cost + '<span class="note ml-1 font-semibold">FM</span></p>' +
        '</div>' +
        action +
      '</div>'
    );
  }

  function renderPanel() {
    if (!selectedIds.length) {
      listBox.innerHTML = '<div class="rounded-lg border border-dashed border-line p-3 text-muted">Nessun pilota selezionato.</div>';
    } else {
      listBox.innerHTML = selectedIds.map(function (id, i) {
        var row = rowById(id);
        return row ? selectedCardHtml(row, i) : '';
      }).join('');
    }

    /* Regolamento D.2 (#165): la parte dello sconto pupillo che supera il suo
       costo si toglie dall'altro pilota, senza scendere sotto 0 (come nel backend) */
    var pupRow = hasPupillo && isSelected(pupilloId()) ? rowById(pupilloId()) : null;
    var pupExcess = pupRow
      ? Math.max(Number(pupRow.dataset.driverPupilloDiscount || 0) - Number(pupRow.dataset.driverCost || 0), 0)
      : 0;

    var total = selectedIds.reduce(function (sum, id) {
      var row = rowById(id);
      if (!row) return sum;
      return sum + (row === pupRow
        ? Number(row.dataset.driverPupilloCost || row.dataset.driverCost)
        : Math.max(Number(row.dataset.driverCost || 0) - pupExcess, 0));
    }, 0);

    var driversCost = selectedIds.reduce(function (sum, id) {
      var row = rowById(id);
      return row ? sum + Number(row.dataset.driverCost || 0) : sum;
    }, 0);
    if (driversCostEl) driversCostEl.textContent = String(driversCost);

    /* Sconto pupillo davvero applicato, eccedenza sull'altro pilota compresa */
    var pupDiscount = driversCost - total;

    /* Lo sconto qualifica si applica solo a selezione completa (come nel backend) */
    if (selectedIds.length === maxDrivers && bonusDiscount) {
      total = Math.max(total - bonusDiscount, 0);
    }

    /* Oltre lo spendibile (ultima staccata compresa) la scelta non si salva:
       niente conferma, bottone spento e nota visibile (#341) */
    var overBudget = total > spendableCredit;
    var outbrake = refreshLastOutbrakeConfirm(total, overBudget);
    totalEl.textContent = String(total);
    /* Rosso anche oltre il saldo: si sta per usare l'ultima staccata */
    totalEl.classList.toggle('text-accent', overBudget || outbrake);
    /* Bloccato (#342): il motivo è già in cima alla pagina */
    if (overBudgetNote) overBudgetNote.hidden = locked || !overBudget;
    if (lastOutbrakeNote) lastOutbrakeNote.hidden = locked || !outbrake;

    if (pupilloDiscountEl) {
      pupilloDiscountEl.textContent = pupDiscount ? '−' + pupDiscount + ' FM' : '—';
      pupilloDiscountEl.classList.toggle('text-ok', pupDiscount > 0);
    }
    /* #359: la riga compare appena il pupillo è scelto, anche con un pilota solo */
    if (pupilloDiscountRow) pupilloDiscountRow.hidden = !pupRow;

    /* #355: sotto zero solo con l'ultima staccata */
    if (remainingEl) {
      var remaining = balance - total;
      remainingEl.textContent = remaining < 0 ? '−' + (-remaining) : String(remaining);
      remainingEl.classList.toggle('text-accent', remaining < 0);
    }

    var full = selectedIds.length === maxDrivers;
    var missingPupillo = hasPupillo && !(pupilloId() && isSelected(pupilloId()));
    if (pupilloNote) pupilloNote.hidden = locked || !(full && missingPupillo);

    if (saveButton) {
      saveButton.disabled = locked || !full || overBudget || missingPupillo;
    }
  }

  /* Ultima staccata (#341): conferma solo se la scelta porta sotto zero */
  function refreshLastOutbrakeConfirm(total, overBudget) {
    var after = balance - total;
    var outbrake = lastOutbrakeAvailable && after < 0 && !overBudget;
    if (!form || !saveButton) return outbrake;
    form.dataset.confirmSkip = outbrake ? 'false' : 'true';
    saveButton.dataset.confirmText = outbrake
      ? 'Con questa scelta i tuoi fantamilioni scendono a −' + (-after) +
        ": usi la tua ultima staccata, una sola per stagione. Dalle gare successive " +
        'non potrai più fare scelte. Fino alla partenza puoi ancora cambiarla.'
      : '';
    return outbrake;
  }

  /* Caselle della griglia: selezione fissa, limite e stellina del pupillo.
     Con un pilota solo (Sprint) il limite non spegne niente: si sostituisce. */
  function refreshSlots() {
    var full = selectedIds.length >= maxDrivers;
    rows.forEach(function (row) {
      var selected = isSelected(row.dataset.driverId);
      var isPup = hasPupillo && pupilloId() === String(row.dataset.driverId);
      var button = row.querySelector('[data-select-driver]');
      var overBudget = row.dataset.overBudget === 'true';
      var off = locked || overBudget || (maxDrivers > 1 && !selected && full);

      row.classList.toggle('is-selected', selected);
      row.classList.toggle('is-off', off);
      if (button) {
        button.disabled = off;
        button.setAttribute('aria-pressed', selected ? 'true' : 'false');
        /* Fuori budget o bloccato: resta il title scritto dal template */
        if (!overBudget && !locked) {
          button.title = off ? 'Hai già scelto ' + maxDrivers + ' piloti: togline uno per cambiare' : '';
        }
      }

      var star = row.querySelector('[data-set-pupillo]');
      if (star) {
        /* #359: già dal primo pilota, così lo sconto si vede subito */
        star.hidden = locked || !(hasPupillo && selected);
        star.textContent = isPup ? '★ Pupillo' : '☆ Pupillo';
        star.setAttribute('aria-pressed', isPup ? 'true' : 'false');
        star.classList.toggle('is-pupillo', isPup);
      }
    });
  }

  function refresh() {
    renderHiddenInputs();
    renderPanel();
    refreshSlots();
  }

  rows.forEach(function (row) {
    var button = row.querySelector('[data-select-driver]');
    if (!button) return;
    button.addEventListener('click', function () {
      var id = String(row.dataset.driverId);
      if (isSelected(id)) {
        selectedIds.splice(selectedIds.indexOf(id), 1);
        if (pupilloInput && pupilloId() === id) pupilloInput.value = '';
      } else {
        /* Nel GP le altre caselle sono già spente; nella Sprint si sostituisce */
        if (selectedIds.length >= maxDrivers) {
          if (maxDrivers > 1) return;
          selectedIds = [];
        }
        selectedIds.push(id);
      }
      refresh();
    });
  });

  /* Pupillo: pulsanti del pannello e stelline delle caselle della griglia */
  if (hasPupillo && pupilloInput) {
    layout.addEventListener('click', function (event) {
      var target = event.target.closest('[data-set-pupillo]');
      if (!target || locked) return;
      var id = String(target.getAttribute('data-set-pupillo'));
      if (!isSelected(id)) return;
      pupilloInput.value = id;
      refresh();
    });
  }

  refresh();
})();
