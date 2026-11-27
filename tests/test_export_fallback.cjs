const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync('src/markdown_to_handwrite/webui/app.js', 'utf8');
const exportCode = source.slice(source.indexOf('async function saveTextExport()'), source.indexOf('function movePage('));
const formatCode = source.slice(source.indexOf('function extractFormatFromPath('), source.indexOf('function renderHistory('));

async function testFallbackDownloadWhenPickerUnavailable() {
  const steps = [];
  const clicked = [];
  const state = { editing: false, rendering: false, exporting: false, pages: ['p1'], outputFormat: 'pdf', files: { pdf: '/output/job1/markdown-to-handwrite.pdf' } };
  const context = {
    state,
    hasPendingPageEdits: () => true,
    savePageEdits: async () => { steps.push('save'); return true; },
    window: {},
    fetch: async (url) => { steps.push(`fetch:${url}`); return { ok: true, blob: async () => new Blob(['pdf']) }; },
    URL: { createObjectURL: () => 'blob:mock', revokeObjectURL: () => {} },
    document: {
      createElement: () => ({
        click() { clicked.push({ href: this.href, download: this.download }); },
        remove() {},
      }),
      body: { append() {} },
    },
    setTimeout,
    Blob,
    addExportRecord: async (rec) => { steps.push(`record:${rec.name}`); },
    showToast: (title, msg, err) => { steps.push(`toast:${title}:${Boolean(err)}`); },
  };
  vm.createContext(context);
  vm.runInContext(exportCode, context);

  await context.saveTextExport();
  assert.deepEqual(steps, [
    'save',
    'fetch:/output/job1/markdown-to-handwrite.pdf',
    'record:手写文稿.pdf',
    'toast:导出成功:false',
  ]);
  assert.deepEqual(clicked, [{ href: 'blob:mock', download: '手写文稿.pdf' }]);
  assert.equal(state.exporting, false);
}

async function testSaveOutputFileThrowsOnMissingFile() {
  const state = { editing: false, rendering: false, exporting: false, pages: ['p1'], outputFormat: 'pdf', files: { pdf: '/output/missing.pdf' } };
  const context = {
    state,
    window: {},
    fetch: async () => ({ ok: false, json: async () => ({ error: '文件不存在。' }) }),
    URL: { createObjectURL: () => 'blob:mock', revokeObjectURL: () => {} },
    document: { createElement: () => ({}), body: { append() {} } },
    setTimeout,
    Blob,
    hasPendingPageEdits: () => false,
    savePageEdits: async () => true,
    addExportRecord: async () => {},
    showToast: () => {},
  };
  vm.createContext(context);
  vm.runInContext(exportCode, context);

  await assert.rejects(() => context.saveOutputFile('/output/missing.pdf', '手写文稿.pdf'), /文件不存在/);
}

function testHistoryFormatRobustness() {
  const context = {};
  vm.createContext(context);
  vm.runInContext(formatCode, context);

  assert.equal(context.historyFormat('期末报告.docx'), 'WORD');
  assert.equal(context.historyFormat('扫描件.jpeg'), 'JPG');
  assert.equal(context.historyFormat('作业1', '/output/job1/markdown-to-handwrite.pdf?v=123'), 'PDF');
  assert.equal(context.historyFormat('无后缀文件名', ''), 'FILE');
  assert.equal(context.historyFormat(null, undefined), 'FILE');
  assert.equal(context.formatHistoryTime(undefined), '—');
}

(async () => {
  await testFallbackDownloadWhenPickerUnavailable();
  await testSaveOutputFileThrowsOnMissingFile();
  testHistoryFormatRobustness();
  console.log('Export fallback, 404 handling, and history format tests passed');
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
