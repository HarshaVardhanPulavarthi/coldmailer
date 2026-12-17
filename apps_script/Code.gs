/**
 * Coldmailer Google Apps Script Bridge
 * ------------------------------------
 * Paste this file into Extensions -> Apps Script in your Google Sheet.
 *
 * Optional (Recommended for rock-solid same-thread Gmail replies):
 *   In Apps Script editor: Services (+) -> "Gmail API" -> Add (identifier: Gmail).
 *
 * Deployment:
 *   Deploy -> New deployment -> Web app
 *   - Execute as: Me
 *   - Who has access: Anyone
 *   Copy the Web app URL into config.yaml -> bridge_url.
 */

const SHEET_NAME = 'Coldmailer';
// Change this secret or use Coldmailer -> Set Bridge Secret in the Sheet menu.
const DEFAULT_BRIDGE_SECRET = 'CHANGE_ME_TO_A_RANDOM_SECRET';

const HEADERS = [
  'Company Name',
  'Email',
  'Notes / Context',
  'Send Initial',
  'Trigger Follow-up',
  'Status',
  'Detected Roles',
  'Chosen Role',
  'Resume Used',
  'Subject',
  'Last Email Body',
  'Fact Source',
  'Follow-up Count',
  'Thread ID',
  'Message ID',
  'Last Sent At',
  'Antigravity Conv ID',
  'Error',
];

function getBridgeSecret_() {
  const prop = PropertiesService.getScriptProperties().getProperty('BRIDGE_SECRET');
  return prop || DEFAULT_BRIDGE_SECRET;
}

function getTargetSheet_() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  let sheet = ss.getSheetByName(SHEET_NAME);
  if (!sheet) {
    sheet = ss.getActiveSheet();
    sheet.setName(SHEET_NAME);
  }
  return sheet;
}

function onOpen() {
  SpreadsheetApp.getUi()
    .createMenu('Coldmailer')
    .addItem('Setup / Repair Sheet', 'setupSheet')
    .addItem('Set Bridge Secret', 'promptBridgeSecret')
    .addSeparator()
    .addItem('Queue Initial Mail (Selected Row)', 'triggerInitialForSelectedRows')
    .addItem('Queue Initial Mail (All Pending)', 'triggerInitialForAllPending')
    .addItem('Approve & Send Draft (Selected Row)', 'onApproveButtonClick')
    .addItem('Send Follow-up (Selected Row)', 'onFollowupButtonClick')
    .addToUi();
}

function promptBridgeSecret() {
  const ui = SpreadsheetApp.getUi();
  const res = ui.prompt(
    'Set Bridge Secret',
    'Enter the same bridge_secret you put in config.yaml:',
    ui.ButtonSet.OK_CANCEL
  );
  if (res.getSelectedButton() === ui.Button.OK) {
    const val = res.getResponseText().trim();
    if (val) {
      PropertiesService.getScriptProperties().setProperty('BRIDGE_SECRET', val);
      ui.alert('Saved BRIDGE_SECRET to Script Properties.');
    }
  }
}

function setupSheet() {
  const sheet = getTargetSheet_();
  const headerRange = sheet.getRange(1, 1, 1, HEADERS.length);
  headerRange.setValues([HEADERS]);
  headerRange
    .setFontWeight('bold')
    .setBackground('#1a73e8')
    .setFontColor('#ffffff')
    .setHorizontalAlignment('center');
  sheet.setFrozenRows(1);

  const maxRows = Math.max(sheet.getMaxRows(), 100);
  if (sheet.getMaxRows() < maxRows) {
    sheet.insertRowsAfter(sheet.getMaxRows(), maxRows - sheet.getMaxRows());
  }

  // Checkbox columns: 4 = Send Initial, 5 = Trigger Follow-up
  const initialCol = HEADERS.indexOf('Send Initial') + 1;
  const followupCol = HEADERS.indexOf('Trigger Follow-up') + 1;
  sheet.getRange(2, initialCol, maxRows - 1, 1).insertCheckboxes();
  sheet.getRange(2, followupCol, maxRows - 1, 1).insertCheckboxes();

  // Helpful widths
  const widths = {
    'Company Name': 180,
    'Email': 230,
    'Notes / Context': 220,
    'Send Initial': 100,
    'Trigger Follow-up': 125,
    'Status': 130,
    'Detected Roles': 190,
    'Chosen Role': 130,
    'Resume Used': 200,
    'Subject': 240,
    'Last Email Body': 320,
    'Fact Source': 240,
    'Follow-up Count': 115,
    'Thread ID': 160,
    'Message ID': 180,
    'Last Sent At': 160,
    'Antigravity Conv ID': 180,
    'Error': 240,
  };
  HEADERS.forEach((h, idx) => {
    sheet.setColumnWidth(idx + 1, widths[h] || 150);
  });

  // Wrap text for email body and error
  const bodyCol = HEADERS.indexOf('Last Email Body') + 1;
  const errCol = HEADERS.indexOf('Error') + 1;
  sheet.getRange(2, bodyCol, maxRows - 1, 1).setWrap(true);
  sheet.getRange(2, errCol, maxRows - 1, 1).setWrap(true);

  SpreadsheetApp.flush();
}

function onApproveButtonClick() {
  const sheet = getTargetSheet_();
  const range = sheet.getActiveRange();
  if (!range || range.getLastRow() < 2) {
    SpreadsheetApp.getUi().alert('Select a row (row 2 or below) with a Draft Ready first.');
    return;
  }
  const startRow = Math.max(2, range.getRow());
  const endRow = range.getLastRow();
  const statusCol = HEADERS.indexOf('Status') + 1;
  const subjCol = HEADERS.indexOf('Subject') + 1;
  const bodyCol = HEADERS.indexOf('Last Email Body') + 1;
  const threadCol = HEADERS.indexOf('Thread ID') + 1;

  for (let r = startRow; r <= endRow; r++) {
    const subj = String(sheet.getRange(r, subjCol).getValue() || '').trim();
    const body = String(sheet.getRange(r, bodyCol).getValue() || '').trim();
    const threadId = String(sheet.getRange(r, threadCol).getValue() || '').trim();
    if (subj && body && !threadId) {
      sheet.getRange(r, statusCol).setValue('Approved');
    }
  }
  SpreadsheetApp.flush();
}

/**
 * Assign this function to a Google Sheets Drawing button ("Send Follow-up")
 * via Insert -> Drawing -> 3-dots -> Assign script -> onFollowupButtonClick.
 */
function onFollowupButtonClick() {
  const sheet = getTargetSheet_();
  const range = sheet.getActiveRange();
  if (!range) {
    SpreadsheetApp.getUi().alert('Select a row (any cell in the company row) first.');
    return;
  }
  const startRow = Math.max(2, range.getRow());
  const endRow = range.getLastRow();
  if (endRow < 2) {
    SpreadsheetApp.getUi().alert('Please select at least one company row (row 2 or below).');
    return;
  }

  const companyCol = HEADERS.indexOf('Company Name') + 1;
  const emailCol = HEADERS.indexOf('Email') + 1;
  const followupCol = HEADERS.indexOf('Trigger Follow-up') + 1;
  const statusCol = HEADERS.indexOf('Status') + 1;
  const threadCol = HEADERS.indexOf('Thread ID') + 1;

  let queued = 0;
  const skipped = [];
  for (let r = startRow; r <= endRow; r++) {
    const company = String(sheet.getRange(r, companyCol).getValue() || '').trim();
    const email = String(sheet.getRange(r, emailCol).getValue() || '').trim();
    const threadId = String(sheet.getRange(r, threadCol).getValue() || '').trim();
    const status = String(sheet.getRange(r, statusCol).getValue() || '').trim();
    if (!company || !email) continue;
    if (!threadId && status !== 'Sent' && !status.startsWith('Follow-up')) {
      skipped.push(company + ' (row ' + r + ': initial email not sent yet)');
      continue;
    }
    sheet.getRange(r, followupCol).setValue(true);
    sheet.getRange(r, statusCol).setValue('Follow-up Queued');
    queued++;
  }
  SpreadsheetApp.flush();
  if (skipped.length > 0) {
    SpreadsheetApp.getUi().alert(
      'Queued follow-up for ' + queued + ' row(s).\nSkipped:\n- ' + skipped.join('\n- ')
    );
  }
}

function triggerInitialForSelectedRows() {
  const sheet = getTargetSheet_();
  const range = sheet.getActiveRange();
  if (!range || range.getLastRow() < 2) return;
  const startRow = Math.max(2, range.getRow());
  const endRow = range.getLastRow();
  const companyCol = HEADERS.indexOf('Company Name') + 1;
  const emailCol = HEADERS.indexOf('Email') + 1;
  const initialCol = HEADERS.indexOf('Send Initial') + 1;
  const statusCol = HEADERS.indexOf('Status') + 1;

  for (let r = startRow; r <= endRow; r++) {
    const company = String(sheet.getRange(r, companyCol).getValue() || '').trim();
    const email = String(sheet.getRange(r, emailCol).getValue() || '').trim();
    if (company && email) {
      sheet.getRange(r, initialCol).setValue(true);
      sheet.getRange(r, statusCol).setValue('Queued');
    }
  }
  SpreadsheetApp.flush();
}

function onApproveButtonClick() {
  const sheet = getTargetSheet_();
  const range = sheet.getActiveRange();
  if (!range || range.getLastRow() < 2) {
    SpreadsheetApp.getUi().alert('Select a row (row 2 or below) with a Draft Ready first.');
    return;
  }
  const startRow = Math.max(2, range.getRow());
  const endRow = range.getLastRow();
  const statusCol = HEADERS.indexOf('Status') + 1;
  const subjCol = HEADERS.indexOf('Subject') + 1;
  const bodyCol = HEADERS.indexOf('Last Email Body') + 1;
  const threadCol = HEADERS.indexOf('Thread ID') + 1;

  for (let r = startRow; r <= endRow; r++) {
    const subj = String(sheet.getRange(r, subjCol).getValue() || '').trim();
    const body = String(sheet.getRange(r, bodyCol).getValue() || '').trim();
    const threadId = String(sheet.getRange(r, threadCol).getValue() || '').trim();
    if (subj && body && !threadId) {
      sheet.getRange(r, statusCol).setValue('Approved');
    }
  }
  SpreadsheetApp.flush();
}

function triggerInitialForAllPending() {
  const sheet = getTargetSheet_();
  const lastRow = sheet.getLastRow();
  if (lastRow < 2) return;
  const companyCol = HEADERS.indexOf('Company Name') + 1;
  const emailCol = HEADERS.indexOf('Email') + 1;
  const initialCol = HEADERS.indexOf('Send Initial') + 1;
  const statusCol = HEADERS.indexOf('Status') + 1;
  const threadCol = HEADERS.indexOf('Thread ID') + 1;

  for (let r = 2; r <= lastRow; r++) {
    const company = String(sheet.getRange(r, companyCol).getValue() || '').trim();
    const email = String(sheet.getRange(r, emailCol).getValue() || '').trim();
    const status = String(sheet.getRange(r, statusCol).getValue() || '').trim();
    const threadId = String(sheet.getRange(r, threadCol).getValue() || '').trim();
    if (company && email && !threadId && (!status || status === 'Pending' || status === 'Error')) {
      sheet.getRange(r, initialCol).setValue(true);
      sheet.getRange(r, statusCol).setValue('Queued');
    }
  }
  SpreadsheetApp.flush();
}

function onApproveButtonClick() {
  const sheet = getTargetSheet_();
  const range = sheet.getActiveRange();
  if (!range || range.getLastRow() < 2) {
    SpreadsheetApp.getUi().alert('Select a row (row 2 or below) with a Draft Ready first.');
    return;
  }
  const startRow = Math.max(2, range.getRow());
  const endRow = range.getLastRow();
  const statusCol = HEADERS.indexOf('Status') + 1;
  const subjCol = HEADERS.indexOf('Subject') + 1;
  const bodyCol = HEADERS.indexOf('Last Email Body') + 1;
  const threadCol = HEADERS.indexOf('Thread ID') + 1;

  for (let r = startRow; r <= endRow; r++) {
    const subj = String(sheet.getRange(r, subjCol).getValue() || '').trim();
    const body = String(sheet.getRange(r, bodyCol).getValue() || '').trim();
    const threadId = String(sheet.getRange(r, threadCol).getValue() || '').trim();
    if (subj && body && !threadId) {
      sheet.getRange(r, statusCol).setValue('Approved');
    }
  }
  SpreadsheetApp.flush();
}

function jsonOut_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

function verifySecret_(secret) {
  const expected = getBridgeSecret_();
  if (!expected || expected === 'CHANGE_ME_TO_A_RANDOM_SECRET') {
    return { ok: false, error: 'BRIDGE_SECRET is not configured in Apps Script.' };
  }
  if (secret !== expected) {
    return { ok: false, error: 'Unauthorized: invalid bridge secret.' };
  }
  return { ok: true };
}

function doGet(e) {
  const params = (e && e.parameter) || {};
  const auth = verifySecret_(params.secret || '');
  if (!auth.ok) return jsonOut_(auth);

  const action = params.action || 'health';
  if (action === 'health') {
    const sheet = getTargetSheet_();
    return jsonOut_({
      ok: true,
      gmailApiEnabled: typeof Gmail !== 'undefined',
      sheetName: sheet.getName(),
      lastRow: sheet.getLastRow(),
    });
  }
  if (action === 'get_rows') {
    return jsonOut_(getRowsPayload_());
  }
  return jsonOut_({ ok: false, error: 'Unknown GET action: ' + action });
}

function doPost(e) {
  let payload = {};
  try {
    payload = JSON.parse((e && e.postData && e.postData.contents) || '{}');
  } catch (err) {
    return jsonOut_({ ok: false, error: 'Invalid JSON body: ' + err.message });
  }

  const auth = verifySecret_(payload.secret || '');
  if (!auth.ok) return jsonOut_(auth);

  const action = payload.action || '';
  const lock = LockService.getScriptLock();
  lock.waitLock(25000);
  try {
    if (action === 'get_rows') {
      return jsonOut_(getRowsPayload_());
    }
    if (action === 'update_row') {
      return jsonOut_(updateRow_(payload));
    }
    if (action === 'append_row') {
      return jsonOut_(appendRow_(payload));
    }
    if (action === 'send_initial') {
      return jsonOut_(sendInitial_(payload));
    }
    if (action === 'send_followup') {
      return jsonOut_(sendFollowup_(payload));
    }
    return jsonOut_({ ok: false, error: 'Unknown POST action: ' + action });
  } catch (err) {
    return jsonOut_({ ok: false, error: String(err && err.stack ? err.stack : err) });
  } finally {
    lock.releaseLock();
  }
}

function getHeaderMap_(sheet) {
  const lastCol = Math.max(sheet.getLastColumn(), HEADERS.length);
  const row1 = sheet.getRange(1, 1, 1, lastCol).getValues()[0];
  const map = {};
  row1.forEach((name, idx) => {
    const key = String(name || '').trim();
    if (key) map[key] = idx + 1;
  });
  return map;
}

function getRowsPayload_() {
  const sheet = getTargetSheet_();
  const lastRow = sheet.getLastRow();
  if (lastRow < 2) {
    return { ok: true, rows: [] };
  }
  const lastCol = Math.max(sheet.getLastColumn(), HEADERS.length);
  const values = sheet.getRange(1, 1, lastRow, lastCol).getValues();
  const headerRow = values[0].map((h) => String(h || '').trim());

  const rows = [];
  for (let i = 1; i < values.length; i++) {
    const rowArr = values[i];
    const obj = { rowIndex: i + 1 };
    let hasAny = false;
    headerRow.forEach((h, cIdx) => {
      if (!h) return;
      const val = rowArr[cIdx];
      if (val !== '' && val !== null && val !== undefined && val !== false) {
        hasAny = true;
      }
      obj[h] = val;
    });
    if (hasAny) {
      rows.push(obj);
    }
  }
  return { ok: true, rows: rows };
}

function setRowFields_(sheet, headerMap, rowIndex, fields) {
  Object.keys(fields).forEach((key) => {
    const col = headerMap[key];
    if (col) {
      sheet.getRange(rowIndex, col).setValue(fields[key]);
    }
  });
  SpreadsheetApp.flush();
}

function onApproveButtonClick() {
  const sheet = getTargetSheet_();
  const range = sheet.getActiveRange();
  if (!range || range.getLastRow() < 2) {
    SpreadsheetApp.getUi().alert('Select a row (row 2 or below) with a Draft Ready first.');
    return;
  }
  const startRow = Math.max(2, range.getRow());
  const endRow = range.getLastRow();
  const statusCol = HEADERS.indexOf('Status') + 1;
  const subjCol = HEADERS.indexOf('Subject') + 1;
  const bodyCol = HEADERS.indexOf('Last Email Body') + 1;
  const threadCol = HEADERS.indexOf('Thread ID') + 1;

  for (let r = startRow; r <= endRow; r++) {
    const subj = String(sheet.getRange(r, subjCol).getValue() || '').trim();
    const body = String(sheet.getRange(r, bodyCol).getValue() || '').trim();
    const threadId = String(sheet.getRange(r, threadCol).getValue() || '').trim();
    if (subj && body && !threadId) {
      sheet.getRange(r, statusCol).setValue('Approved');
    }
  }
  SpreadsheetApp.flush();
}

function updateRow_(payload) {
  const sheet = getTargetSheet_();
  const headerMap = getHeaderMap_(sheet);
  const rowIndex = Number(payload.rowIndex);
  if (!rowIndex || rowIndex < 2) {
    return { ok: false, error: 'Invalid rowIndex' };
  }
  setRowFields_(sheet, headerMap, rowIndex, payload.fields || {});
  return { ok: true, rowIndex: rowIndex };
}

function appendRow_(payload) {
  const sheet = getTargetSheet_();
  const headerMap = getHeaderMap_(sheet);
  const company = String(payload.company || '').trim();
  const email = String(payload.email || '').trim();
  const notes = String(payload.notes || '').trim();
  const autoQueue = Boolean(payload.autoQueue);

  if (!email) {
    return { ok: false, error: 'Missing email' };
  }

  const companyCol = headerMap['Company Name'];
  const emailCol = headerMap['Email'];
  const lastRow = sheet.getLastRow();

  // Deduplicate by email and find first empty row
  let targetRow = 0;
  if (lastRow >= 2 && emailCol) {
    const emailVals = sheet.getRange(2, emailCol, lastRow - 1, 1).getValues();
    const companyVals = companyCol ? sheet.getRange(2, companyCol, lastRow - 1, 1).getValues() : [];
    for (let i = 0; i < emailVals.length; i++) {
      const existingEmail = String(emailVals[i][0] || '').trim().toLowerCase();
      const existingCompany = companyCol ? String(companyVals[i][0] || '').trim() : '';
      if (existingEmail && existingEmail === email.toLowerCase()) {
        return { ok: true, duplicate: true, rowIndex: i + 2 };
      }
      if (!targetRow && !existingEmail && !existingCompany) {
        targetRow = i + 2;
      }
    }
  }
  if (!targetRow) {
    targetRow = Math.max(2, lastRow + 1);
  }

  const fields = {
    'Company Name': company,
    'Email': email,
    'Notes / Context': notes,
    'Send Initial': autoQueue,
    'Status': autoQueue ? 'Queued' : 'Pending',
  };
  setRowFields_(sheet, headerMap, targetRow, fields);
  return { ok: true, duplicate: false, rowIndex: targetRow };
}

function encodeMimeHeaderUtf8_(text) {
  const b64 = Utilities.base64Encode(Utilities.newBlob(String(text)).getBytes());
  return '=?UTF-8?B?' + b64 + '?=';
}

function wrapBase64_(b64) {
  return b64.replace(/(.{76})/g, '$1\r\n');
}

function buildRawMime_({ to, fromHeader, subject, body, htmlBody, inReplyTo, references, attachmentName, attachmentBase64 }) {
  const headers = [];
  if (fromHeader) headers.push('From: ' + fromHeader);
  headers.push('To: ' + to);
  headers.push('Subject: ' + encodeMimeHeaderUtf8_(subject));
  headers.push('MIME-Version: 1.0');
  if (inReplyTo) headers.push('In-Reply-To: ' + inReplyTo);
  if (references) headers.push('References: ' + references);

  const bodyB64 = wrapBase64_(Utilities.base64Encode(Utilities.newBlob(String(body)).getBytes()));
  const htmlB64 = htmlBody
    ? wrapBase64_(Utilities.base64Encode(Utilities.newBlob(String(htmlBody)).getBytes()))
    : '';

  let bodySectionHeaders = '';
  let bodySectionPayload = '';

  if (htmlB64) {
    const altBoundary = 'coldmailer_alt_' + Utilities.getUuid().replace(/-/g, '');
    bodySectionHeaders = 'Content-Type: multipart/alternative; boundary="' + altBoundary + '"';
    bodySectionPayload = [
      '--' + altBoundary,
      'Content-Type: text/plain; charset="UTF-8"',
      'Content-Transfer-Encoding: base64',
      '',
      bodyB64,
      '--' + altBoundary,
      'Content-Type: text/html; charset="UTF-8"',
      'Content-Transfer-Encoding: base64',
      '',
      htmlB64,
      '--' + altBoundary + '--',
      '',
    ].join('\r\n');
  } else {
    bodySectionHeaders = 'Content-Type: text/plain; charset="UTF-8"\r\nContent-Transfer-Encoding: base64';
    bodySectionPayload = bodyB64;
  }

  if (attachmentBase64 && attachmentName) {
    const boundary = 'coldmailer_' + Utilities.getUuid().replace(/-/g, '');
    headers.push('Content-Type: multipart/mixed; boundary="' + boundary + '"');
    const parts = [
      '--' + boundary,
      bodySectionHeaders,
      '',
      bodySectionPayload,
      '--' + boundary,
      'Content-Type: application/pdf; name="' + attachmentName.replace(/"/g, '') + '"',
      'Content-Disposition: attachment; filename="' + attachmentName.replace(/"/g, '') + '"',
      'Content-Transfer-Encoding: base64',
      '',
      wrapBase64_(attachmentBase64),
      '--' + boundary + '--',
      '',
    ];
    return headers.join('\r\n') + '\r\n\r\n' + parts.join('\r\n');
  }

  headers.push(bodySectionHeaders);
  return headers.join('\r\n') + '\r\n\r\n' + bodySectionPayload;
}

function extractMessageIdHeader_(gmailMsgId) {
  try {
    const meta = Gmail.Users.Messages.get('me', gmailMsgId, {
      format: 'metadata',
      metadataHeaders: ['Message-ID', 'Message-Id'],
    });
    const hdrs = (meta && meta.payload && meta.payload.headers) || [];
    for (let i = 0; i < hdrs.length; i++) {
      if (String(hdrs[i].name || '').toLowerCase() === 'message-id') {
        return hdrs[i].value || '';
      }
    }
  } catch (err) {}
  return '';
}

function sendInitial_(payload) {
  const sheet = getTargetSheet_();
  const headerMap = getHeaderMap_(sheet);
  const rowIndex = Number(payload.rowIndex);
  const to = String(payload.to || '').trim();
  const subject = String(payload.subject || '').trim();
  const body = String(payload.body || '').trim();
  const htmlBody = String(payload.htmlBody || '').trim();
  const senderName = String(payload.senderName || '').trim();

  if (!to || !subject || !body) {
    return { ok: false, error: 'Missing to, subject, or body' };
  }

  let threadId = '';
  let messageIdHeader = '';
  let method = 'gmail_api';

  if (typeof Gmail !== 'undefined') {
    const me = Session.getEffectiveUser().getEmail() || Session.getActiveUser().getEmail();
    const fromHeader = senderName && me ? '"' + senderName.replace(/"/g, '') + '" <' + me + '>' : me;
    const rawMime = buildRawMime_({
      to: to,
      fromHeader: fromHeader,
      subject: subject,
      body: body,
      htmlBody: htmlBody,
      attachmentName: payload.attachmentName || '',
      attachmentBase64: payload.attachmentBase64 || '',
    });
    const encoded = Utilities.base64EncodeWebSafe(Utilities.newBlob(rawMime).getBytes());
    const sent = Gmail.Users.Messages.send({ raw: encoded }, 'me');
    threadId = sent.threadId || '';
    messageIdHeader = extractMessageIdHeader_(sent.id);
  } else {
    method = 'gmail_app_fallback';
    const opts = {};
    if (senderName) opts.name = senderName;
    if (htmlBody) opts.htmlBody = htmlBody;
    if (payload.attachmentBase64 && payload.attachmentName) {
      const bytes = Utilities.base64Decode(payload.attachmentBase64);
      opts.attachments = [Utilities.newBlob(bytes, 'application/pdf', payload.attachmentName)];
    }
    const draft = GmailApp.createDraft(to, subject, body, opts);
    const msg = draft.send();
    threadId = msg.getThread().getId();
    try {
      messageIdHeader = msg.getHeader('Message-ID') || '';
    } catch (e) {}
  }

  const nowIso = new Date().toISOString();
  if (rowIndex >= 2) {
    const fields = Object.assign({}, payload.sheetFields || {}, {
      'Send Initial': false,
      'Status': 'Sent',
      'Subject': subject,
      'Last Email Body': body,
      'Follow-up Count': 0,
      'Thread ID': threadId,
      'Message ID': messageIdHeader,
      'Last Sent At': nowIso,
      'Error': '',
    });
    setRowFields_(sheet, headerMap, rowIndex, fields);
  }

  return {
    ok: true,
    method: method,
    threadId: threadId,
    messageId: messageIdHeader,
    sentAt: nowIso,
  };
}

function sendFollowup_(payload) {
  const sheet = getTargetSheet_();
  const headerMap = getHeaderMap_(sheet);
  const rowIndex = Number(payload.rowIndex);
  const to = String(payload.to || '').trim();
  const origSubject = String(payload.subject || '').trim();
  const subject = origSubject.toLowerCase().startsWith('re:') ? origSubject : 'Re: ' + origSubject;
  const body = String(payload.body || '').trim();
  const htmlBody = String(payload.htmlBody || '').trim();
  const senderName = String(payload.senderName || '').trim();
  let threadId = String(payload.threadId || '').trim();
  let messageIdHeader = String(payload.messageId || '').trim();
  const followupCount = Number(payload.followupCount || 1);

  if (!to || !body) {
    return { ok: false, error: 'Missing to or body for follow-up' };
  }

  let method = 'gmail_api';
  let newMessageIdHeader = messageIdHeader;

  if (typeof Gmail !== 'undefined') {
    const me = Session.getEffectiveUser().getEmail() || Session.getActiveUser().getEmail();
    const fromHeader = senderName && me ? '"' + senderName.replace(/"/g, '') + '" <' + me + '>' : me;
    const rawMime = buildRawMime_({
      to: to,
      fromHeader: fromHeader,
      subject: subject,
      body: body,
      htmlBody: htmlBody,
      inReplyTo: messageIdHeader || undefined,
      references: messageIdHeader || undefined,
      attachmentName: payload.attachmentName || '',
      attachmentBase64: payload.attachmentBase64 || '',
    });
    const encoded = Utilities.base64EncodeWebSafe(Utilities.newBlob(rawMime).getBytes());
    const resource = threadId ? { raw: encoded, threadId: threadId } : { raw: encoded };
    const sent = Gmail.Users.Messages.send(resource, 'me');
    threadId = sent.threadId || threadId;
    const latestMsgId = extractMessageIdHeader_(sent.id);
    if (latestMsgId) newMessageIdHeader = latestMsgId;
  } else {
    method = 'gmail_app_fallback';
    const opts = {};
    if (senderName) opts.name = senderName;
    if (htmlBody) opts.htmlBody = htmlBody;
    if (payload.attachmentBase64 && payload.attachmentName) {
      const bytes = Utilities.base64Decode(payload.attachmentBase64);
      opts.attachments = [Utilities.newBlob(bytes, 'application/pdf', payload.attachmentName)];
    }
    let thread = null;
    if (threadId) {
      try {
        thread = GmailApp.getThreadById(threadId);
      } catch (e) {}
    }
    if (thread) {
      thread.replyAll(body, opts);
      threadId = thread.getId();
    } else {
      const draft = GmailApp.createDraft(to, subject, body, opts);
      const msg = draft.send();
      threadId = msg.getThread().getId();
    }
  }

  const nowIso = new Date().toISOString();
  if (rowIndex >= 2) {
    const fields = Object.assign({}, payload.sheetFields || {}, {
      'Trigger Follow-up': false,
      'Status': 'Follow-up #' + followupCount + ' Sent',
      'Last Email Body': body,
      'Follow-up Count': followupCount,
      'Thread ID': threadId,
      'Message ID': newMessageIdHeader,
      'Last Sent At': nowIso,
      'Error': '',
    });
    setRowFields_(sheet, headerMap, rowIndex, fields);
  }

  return {
    ok: true,
    method: method,
    threadId: threadId,
    messageId: newMessageIdHeader,
    sentAt: nowIso,
  };
}
