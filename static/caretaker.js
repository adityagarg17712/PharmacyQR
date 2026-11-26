// ─── Caretaker Portal State ───
let caretakerData = null;
let activePatientIndex = 0;

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({ '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;' }[c]));
}

// ─── Initialize ───
document.addEventListener('DOMContentLoaded', () => {
  loadCaretakerData();
});

// ─── Fetch Caretaker and Linked Patients Data ───
async function loadCaretakerData() {
  try {
    const res = await fetch('/api/caretaker/patients');
    if (res.status === 401 || res.status === 403) { window.location.href = '/login?role=caretaker'; return; }
    if (!res.ok) throw new Error('Failed to load caretaker data');
    caretakerData = await res.json();

    renderCaretakerHeader();
    renderOverviewMetrics();
    renderPatientChips();
    renderActivePatient();
  } catch (err) {
    console.error('Error loading caretaker data:', err);
    alert('Unable to load caretaker data: ' + err.message);
  }
}

// ─── Render Caretaker Top Header ───
function renderCaretakerHeader() {
  if (caretakerData && caretakerData.caretaker) {
    document.getElementById('caretaker-name-display').textContent = caretakerData.caretaker.name;
  }
}

// ─── Overview Hero Metrics ───
function renderOverviewMetrics() {
  const patients = (caretakerData && caretakerData.patients) || [];
  document.getElementById('val-total-patients').textContent = patients.length;

  let totalScheduled = 0;
  let totalTaken = 0;
  let pendingCount = 0;
  let totalRefills = 0;

  patients.forEach(p => {
    if (p.adherence_today) {
      totalScheduled += p.adherence_today.scheduled || 0;
      totalTaken += p.adherence_today.taken || 0;
      pendingCount += p.adherence_today.pending || 0;
    }
    if (p.refill_requests) {
      totalRefills += p.refill_requests.filter(r => r.status !== 'completed').length;
    }
  });

  const adherenceScore = totalScheduled > 0 ? Math.round((totalTaken / totalScheduled) * 100) : 100;
  document.getElementById('val-adherence').textContent = `${adherenceScore}%`;
  document.getElementById('val-pending-doses').textContent = pendingCount;
  document.getElementById('val-active-refills').textContent = totalRefills;
}

// ─── Patient Selector Chips ───
function renderPatientChips() {
  const container = document.getElementById('patient-chips-container');
  container.innerHTML = '';
  const patients = (caretakerData && caretakerData.patients) || [];

  if (patients.length === 0) {
    container.innerHTML = `<span style="color:var(--muted); font-size:14px;">No patients linked yet. Click "+ Link Patient" to start.</span>`;
    return;
  }

  patients.forEach((pt, idx) => {
    const chip = document.createElement('button');
    chip.className = `patient-chip ${idx === activePatientIndex ? 'active' : ''}`;
    chip.innerHTML = `
      <span>👤 ${esc(pt.name)}</span>
      <span class="rel-tag">${esc(pt.relationship || 'Family')}</span>
    `;
    chip.onclick = () => {
      activePatientIndex = idx;
      renderPatientChips();
      renderActivePatient();
    };
    container.appendChild(chip);
  });
}

// ─── Render Active Patient Details & Sections ───
function renderActivePatient() {
  const patients = (caretakerData && caretakerData.patients) || [];
  const emptyState = document.getElementById('no-patient-state');
  const contentState = document.getElementById('active-patient-content');

  if (patients.length === 0 || !patients[activePatientIndex]) {
    emptyState.style.display = 'block';
    contentState.style.display = 'none';
    return;
  }

  emptyState.style.display = 'none';
  contentState.style.display = 'block';

  const pt = patients[activePatientIndex];

  // Header banner
  document.getElementById('pt-name').textContent = pt.name;
  document.getElementById('pt-relationship').textContent = pt.relationship || 'Family';
  document.getElementById('pt-phone').textContent = pt.phone;
  document.getElementById('pt-age').textContent = pt.age ? `${pt.age} yrs` : 'Age not recorded';
  document.getElementById('pt-adherence-badge').textContent = `Today: ${pt.adherence_today.percentage}% (${pt.adherence_today.taken}/${pt.adherence_today.scheduled} doses)`;

  const rx = pt.prescription;
  const rxCodeSpan = document.getElementById('pt-rx-code');
  if (rx && rx.rx_code) {
    rxCodeSpan.textContent = rx.rx_code;
    document.getElementById('btn-view-schedule').onclick = () => window.open(`/schedule/${rx.rx_code}`, '_blank');
    document.getElementById('btn-show-qr').onclick = () => showQrModal(rx.rx_code, pt.name);
  } else {
    rxCodeSpan.textContent = 'None assigned';
  }

  // Render Doses Timeline
  renderDosesTimeline(pt);

  // Render Care Notes
  renderCareNotes(pt);

  // Render Refills
  renderRefills(pt);

  // Update Emergency Actions
  setupEmergencyActions(pt);
}

// ─── Format 24h to 12h time string ───
function formatTime12(timeStr) {
  if (!timeStr) return '--:--';
  const [h, m] = timeStr.split(':');
  const hour = parseInt(h);
  const ampm = hour >= 12 ? 'PM' : 'AM';
  const dh = hour > 12 ? hour - 12 : (hour === 0 ? 12 : hour);
  return `${dh}:${m} ${ampm}`;
}

// ─── Render Daily Dose Timeline ───
function renderDosesTimeline(pt) {
  const container = document.getElementById('doses-timeline-container');
  container.innerHTML = '';

  const medicines = pt.medicines || [];
  if (medicines.length === 0) {
    container.innerHTML = `<div style="text-align:center; padding:30px; color:var(--muted);">No medicines prescribed yet for this patient.</div>`;
    return;
  }

  // Group doses into morning, afternoon, night
  const slots = [
    { key: 'morning', label: 'Morning Slot', icon: '🌅' },
    { key: 'afternoon', label: 'Afternoon Slot', icon: '☀️' },
    { key: 'night', label: 'Night Slot', icon: '🌙' },
  ];

  slots.forEach(slotDef => {
    const slotDoses = [];
    medicines.forEach(m => {
      const targetSlot = (m.slots || []).find(s => s.slot === slotDef.key);
      if (targetSlot) {
        slotDoses.push({
          med: m,
          slot: targetSlot
        });
      }
    });

    if (slotDoses.length > 0) {
      const block = document.createElement('div');
      block.className = 'slot-block';
      block.innerHTML = `
        <div class="slot-header">
          <span class="slot-icon">${slotDef.icon}</span>
          <span>${slotDef.label}</span>
        </div>
      `;

      slotDoses.forEach(({ med, slot }) => {
        const isTaken = slot.status === 'taken';
        const card = document.createElement('div');
        card.className = `dose-item ${isTaken ? 'taken' : ''}`;

        const rxCode = pt.prescription ? pt.prescription.rx_code : '';
        const statusHtml = isTaken
          ? `<span class="status-pill taken">✅ Taken at ${esc(slot.taken_at ? slot.taken_at.split(' ')[1] || slot.taken_at : 'Today')} ${slot.logged_by === 'caretaker' ? '(by Caretaker)' : ''}</span>`
          : `<span class="status-pill pending">⏳ Pending</span>`;

        card.innerHTML = `
          <div class="dose-item-info">
            <h4>${esc(med.name)}</h4>
            <div class="dose-meta">
              <span>⏰ ${formatTime12(slot.time)}</span>
              <span>•</span>
              <span>📝 ${esc(med.instruction)}</span>
              <span>•</span>
              ${statusHtml}
            </div>
          </div>
          <div class="dose-item-actions">
            ${isTaken
              ? `<button class="btn-undo" type="button">↩ Undo</button>`
              : `<button class="btn-taken-behalf" type="button">✅ Mark Taken on Behalf</button>`}
            <button class="btn-whatsapp-nudge" type="button">💬 Remind</button>
          </div>
        `;
        const actBtn = card.querySelector(isTaken ? '.btn-undo' : '.btn-taken-behalf');
        actBtn.addEventListener('click', () => (isTaken ? undoDose : markTakenBehalf)(rxCode, med.name, slotDef.key));
        card.querySelector('.btn-whatsapp-nudge').addEventListener('click', () =>
          sendWhatsAppNudge(pt.phone, pt.name, med.name, formatTime12(slot.time), med.instruction));
        block.appendChild(card);
      });

      container.appendChild(block);
    }
  });
}

// ─── Mark Taken on Behalf of Patient ───
async function markTakenBehalf(rxCode, medName, doseSlot) {
  if (!rxCode) return alert('Prescription code missing.');
  try {
    const res = await fetch('/api/dose-log', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        rx_code: rxCode,
        medicine_name: medName,
        dose_slot: doseSlot,
        status: 'taken',
        logged_by: 'caretaker'
      })
    });
    if (!res.ok) throw new Error((await res.json().catch(()=>({}))).error || 'Failed to record dose');
    await loadCaretakerData();
  } catch (err) {
    alert('Error: ' + err.message);
  }
}

// ─── Undo Dose ───
async function undoDose(rxCode, medName, doseSlot) {
  if (!rxCode) return;
  try {
    const res = await fetch('/api/dose-log', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        rx_code: rxCode,
        medicine_name: medName,
        dose_slot: doseSlot,
        status: 'pending'
      })
    });
    if (!res.ok) throw new Error((await res.json().catch(()=>({}))).error || 'Failed to reset dose');
    await loadCaretakerData();
  } catch (err) {
    alert('Error: ' + err.message);
  }
}

// ─── WhatsApp Nudge ───
function sendWhatsAppNudge(rawPhone, patientName, medName, timeStr, instruction) {
  let digits = rawPhone.replace(/[^0-9]/g, '');
  if (digits.length === 10) digits = '91' + digits;

  const msg = `Hi ${patientName}! 💊 Friendly reminder from your Caretaker to take ${medName} scheduled at ${timeStr} (${instruction}). Stay healthy and let me know once taken!`;
  window.open(`https://wa.me/${digits}?text=${encodeURIComponent(msg)}`, '_blank');
}

// ─── Render Care Notes ───
function renderCareNotes(pt) {
  const list = document.getElementById('care-notes-list');
  list.innerHTML = '';
  const notes = pt.recent_notes || [];

  if (notes.length === 0) {
    list.innerHTML = `<div style="color:var(--muted); font-size:13px; text-align:center; padding:12px;">No care notes recorded yet.</div>`;
    return;
  }

  notes.forEach(n => {
    const item = document.createElement('div');
    item.className = 'note-item';
    item.innerHTML = `
      <div class="note-header">
        <span class="cat-badge">${esc(n.category || 'General')}</span>
        <span>${esc(n.created_at || 'Recently')}</span>
      </div>
      <div>${esc(n.note_text)}</div>
    `;
    list.appendChild(item);
  });
}

// ─── Add Care Note ───
async function handleAddNote(e) {
  e.preventDefault();
  const patients = (caretakerData && caretakerData.patients) || [];
  const pt = patients[activePatientIndex];
  if (!pt) return;

  const textInput = document.getElementById('note-text-input');
  const catSelect = document.getElementById('note-category-select');
  const noteText = textInput.value.trim();
  const category = catSelect.value;

  if (!noteText) return;

  try {
    const res = await fetch('/api/caretaker/notes', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        patient_id: pt.patient_id,
        note_text: noteText,
        category: category
      })
    });
    if (!res.ok) throw new Error((await res.json().catch(()=>({}))).error || 'Failed to save note');
    textInput.value = '';
    await loadCaretakerData();
  } catch (err) {
    alert('Error adding note: ' + err.message);
  }
}

// ─── Render Refill Requests ───
function renderRefills(pt) {
  const container = document.getElementById('refills-list');
  container.innerHTML = '';
  const refills = pt.refill_requests || [];

  if (refills.length === 0) {
    container.innerHTML = `<div style="color:var(--muted); font-size:13px; text-align:center; padding:12px;">No pending refill requests.</div>`;
    return;
  }

  refills.forEach(r => {
    const item = document.createElement('div');
    item.className = 'refill-item';
    item.innerHTML = `
      <div class="refill-info">
        <strong>💊 ${esc(r.medicine_name)}</strong>
        <span>${esc(r.notes || 'Refill requested')} · ${r.created_at ? esc(r.created_at.split(' ')[0]) : ''}</span>
      </div>
      <span class="refill-badge ${esc(r.status)}">${esc(r.status)}</span>
    `;
    container.appendChild(item);
  });
}

// ─── Open Request Refill Modal ───
function openRefillModal() {
  const patients = (caretakerData && caretakerData.patients) || [];
  const pt = patients[activePatientIndex];
  if (!pt) return;

  const select = document.getElementById('refill-med-select');
  select.innerHTML = '<option value="All Prescribed Medications">All Prescribed Medications</option>';
  (pt.medicines || []).forEach(m => {
    const opt = document.createElement('option');
    opt.value = m.name;
    opt.textContent = m.name;
    select.appendChild(opt);
  });

  document.getElementById('refill-modal').classList.add('active');
}

function closeRefillModal() {
  document.getElementById('refill-modal').classList.remove('active');
}

async function handleRefillSubmit(e) {
  e.preventDefault();
  const patients = (caretakerData && caretakerData.patients) || [];
  const pt = patients[activePatientIndex];
  if (!pt) return;

  const medName = document.getElementById('refill-med-select').value;
  const notes = document.getElementById('refill-notes-input').value.trim();

  try {
    const res = await fetch('/api/caretaker/refill', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        patient_id: pt.patient_id,
        prescription_id: pt.prescription ? pt.prescription.id : null,
        medicine_name: medName,
        notes: notes
      })
    });
    if (!res.ok) throw new Error((await res.json().catch(()=>({}))).error || 'Failed to request refill');
    closeRefillModal();
    document.getElementById('refill-notes-input').value = '';
    alert('✅ Refill request sent to the chemist!');
    await loadCaretakerData();
  } catch (err) {
    alert('Error: ' + err.message);
  }
}

// ─── Emergency & Care Circle Actions ───
function setupEmergencyActions(pt) {
  const callBtn = document.getElementById('btn-call-patient');
  const waBtn = document.getElementById('btn-wa-patient');

  let digits = (pt.phone || '').replace(/[^0-9]/g, '');
  callBtn.href = `tel:${digits}`;

  if (digits.length === 10) digits = '91' + digits;
  waBtn.href = `https://wa.me/${digits}`;
}

// ─── Link Patient Modal ───
function openLinkPatientModal() {
  document.getElementById('link-patient-modal').classList.add('active');
}

function closeLinkPatientModal() {
  document.getElementById('link-patient-modal').classList.remove('active');
}

async function handleLinkPatientSubmit(e) {
  e.preventDefault();
  const query = document.getElementById('link-query-input').value.trim();
  const relationship = document.getElementById('link-rel-select').value;

  try {
    const res = await fetch('/api/caretaker/link-patient', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query, relationship })
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Failed to link patient');

    closeLinkPatientModal();
    document.getElementById('link-query-input').value = '';
    alert(`✅ Successfully linked ${data.patient_name} to your dashboard!`);
    await loadCaretakerData();
  } catch (err) {
    alert('Error: ' + err.message);
  }
}

// ─── QR Preview Modal ───
function showQrModal(rxCode, patientName) {
  const modal = document.getElementById('qr-modal');
  const img = document.getElementById('qr-modal-image');
  const label = document.getElementById('qr-modal-label');

  label.textContent = `Prescription QR for ${patientName} (${rxCode})`;
  img.src = `/api/qr-image/${rxCode}`;
  modal.classList.add('active');
}

function closeQrModal() {
  document.getElementById('qr-modal').classList.remove('active');
}

// ─── Logout ───
async function handleLogout() {
  await fetch('/api/auth/logout', { method: 'POST' });
  window.location.href = '/login';
}
