const { test, expect } = require('@playwright/test');

async function openWorkingDocument(page) {
  await page.route('**/api/model-setup', route => route.fulfill({ status: 200,
    contentType: 'application/json', body: JSON.stringify({ ready: true, standard_ready: true,
      models: { qwen: { cached: true }, bge: { cached: true } } }) }));
  await page.goto('/');
  await page.waitForFunction(() => window.__ARBRELLIS_READY__ === true);
  await page.evaluate(() => {
    const doc = { id: 900, uid: 'selected-source-uid', name: 'Selected source.md', content: 'Alpha evidence. Tail context.',
      revision: 7, facts: [], annotations: [] };
    const chat = { id: 'snapshot-chat', title: 'Snapshot chat', agent_plugin_id: 'codex',
      document: doc, messages: [] };
    activeEntity = 'chats'; selectedChat = chat; selectedChatId = chat.id;
    selectedDocument = doc; selectedDocumentId = doc.id;
    entityPanel.hidden = false; renderChatDetail(chat);
  });
}

async function selectQuote(page, quote) {
  await page.evaluate(quote => {
    const root = document.querySelector('.chat-document-preview');
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let node; while (walker.nextNode()) {
      if (walker.currentNode.data.includes(quote)) { node = walker.currentNode; break; }
    }
    if (!node) throw new Error('Missing fixture quote');
    const start = node.data.indexOf(quote), range = document.createRange();
    range.setStart(node, start); range.setEnd(node, start + quote.length);
    const selection = window.getSelection(); selection.removeAllRanges(); selection.addRange(range);
    updateDocumentSelection();
  }, quote);
}

// The source can refresh while a note editor is open. Its saved selection must
// still describe the original snapshot, allowing the server to reject it safely.
test('annotation submits its selected source revision and exact untrimmed quote', async ({ page }) => {
  await openWorkingDocument(page);
  await selectQuote(page, ' evidence. ');
  await page.locator('.document-annotate-button').click();
  await page.evaluate(() => { selectedDocument = { ...selectedDocument, id: 901, revision: 8 }; });
  await page.locator('#annotation-text').fill('Evidence note');
  await page.route('**/api/documents/900/annotations', route => route.fulfill({ status: 400,
    contentType: 'application/json', body: JSON.stringify({ error: 'Source changed. Refresh.' }) }));
  const request = page.waitForRequest(request => request.url().endsWith('/api/documents/900/annotations'));
  await page.locator('#annotation-save').click();
  expect((await request).postDataJSON()).toEqual({ note: 'Evidence note', document_start: 5,
    document_end: 16, document_revision: 7, document_uid: 'selected-source-uid', quote: ' evidence. ' });
  await expect(page.locator('#annotation-status')).toContainText('Source changed');
});

test('reference tray retains raw selected text and the selected document revision', async ({ page }) => {
  await openWorkingDocument(page);
  await selectQuote(page, ' evidence. ');
  await page.locator('.chat-reference-action').click();
  expect(await page.evaluate(() => pendingChatReferences)).toEqual([{ document_id: 900,
    document_revision: 7, document_uid: 'selected-source-uid', document_start: 5, document_end: 16, quote: ' evidence. ' }]);
});

test('extraction sends the selected source snapshot for commit-time validation', async ({ page }) => {
  await openWorkingDocument(page);
  await selectQuote(page, 'Alpha evidence.');
  await page.route('**/api/integrations', route => route.fulfill({ status: 400,
    contentType: 'application/json', body: JSON.stringify({ error: 'Source changed. Refresh.' }) }));
  const request = page.waitForRequest(request => request.url().endsWith('/api/integrations'));
  await page.locator('.document-extract-button').click();
  expect((await request).postDataJSON()).toMatchObject({ source: 'Selected source.md',
    document_id: 900, document_revision: 7, document_uid: 'selected-source-uid', document_start: 0, document_end: 15,
    highlight: 'Alpha evidence.', source_segments: [[0, 15]] });
});
