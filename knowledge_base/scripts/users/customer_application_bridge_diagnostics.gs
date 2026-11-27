/**
 * Optional read-only diagnostic for the outbound customer application bridge.
 * Add as a SEPARATE file in the same GAS project as the current bridge.
 * Run diagnoseNexusApplicationImport manually; do not install a trigger.
 * No import, approval, account creation, Gmail access, or spreadsheet writes.
 * Logs fixed stage names only, never raw exceptions, properties, or cell data.
 */
function diagnoseNexusApplicationImport() {
  var stage = 'CONFIG';
  try {
    var config = nexusConfig_();
    console.log('NEXUS_DIAG_OK_CONFIG');

    stage = 'MAILBOX';
    nexusMailbox_(config);
    console.log('NEXUS_DIAG_OK_MAILBOX');

    stage = 'PING';
    var status = nexusPing_(config);
    console.log('NEXUS_DIAG_OK_PING');

    stage = 'SPREADSHEET';
    var spreadsheet = SpreadsheetApp.openById(NEXUS_BRIDGE_.spreadsheetId);
    if (spreadsheet.getId() !== NEXUS_BRIDGE_.spreadsheetId) nexusFail_();
    console.log('NEXUS_DIAG_OK_SPREADSHEET');

    stage = 'SHEET';
    var sheet = spreadsheet.getSheetById(NEXUS_BRIDGE_.sheetId);
    if (!sheet || sheet.getSheetId() !== NEXUS_BRIDGE_.sheetId) nexusFail_();
    console.log('NEXUS_DIAG_OK_SHEET');

    stage = 'HEADERS';
    var headers = sheet.getRange(1, 1, 1, 6).getDisplayValues();
    if (JSON.stringify(headers) !== JSON.stringify([NEXUS_BRIDGE_.headers])) nexusFail_();
    console.log('NEXUS_DIAG_OK_HEADERS');

    stage = 'ROWS';
    var last = sheet.getLastRow();
    if (!Number.isSafeInteger(last) || last < 1) nexusFail_();
    var count = Math.min(200, Math.max(0, last - status.next_row + 1));
    var rows = count ? sheet.getRange(status.next_row, 1, count, 6).getDisplayValues() : [];
    if (rows.length !== count || rows.some(function (row) {
      return !Array.isArray(row) || row.length !== 6 || row.some(function (cell) {
        return typeof cell !== 'string';
      });
    })) nexusFail_();
    console.log('NEXUS_DIAG_OK_ROWS');
    console.log('NEXUS_DIAG_READ_ONLY_COMPLETE');
  } catch (ignored) {
    // stage is assigned only fixed local labels above. Never print ignored.
    console.log('NEXUS_DIAG_FAILED_' + stage);
  }
}