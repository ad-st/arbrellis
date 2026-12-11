const { test, expect } = require('@playwright/test');

async function openWorkspace(page) {
  await page.route('**/api/model-setup', route => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ profile: 'standard', ready: true, standard_ready: true,
      models: { qwen: { cached: true }, bge: { cached: true }, t5gemma: { cached: false } } }),
  }));
  await page.goto('/');
  await page.waitForFunction(() => window.__ARBRELLIS_READY__ === true);
}

async function showDocument(page, doc) {
  await page.evaluate(doc => {
    activeEntity = 'docs'; selectedDocument = doc; selectedDocumentId = doc.id;
    entityPanel.hidden = false; renderDocumentDetail(doc);
  }, doc);
}

async function selectText(page, first, last = first, root = '.document-preview') {
  return page.evaluate(({ first, last, root }) => {
    const container = document.querySelector(root);
    const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT);
    const nodes = []; while (walker.nextNode()) nodes.push(walker.currentNode);
    const start = nodes.find(node => node.data.includes(first));
    const end = [...nodes].reverse().find(node => node.data.includes(last));
    if (!start || !end) throw new Error('Selection fixture text is missing');
    const range = document.createRange();
    range.setStart(start, start.data.indexOf(first));
    range.setEnd(end, end.data.lastIndexOf(last) + last.length);
    const selection = window.getSelection(); selection.removeAllRanges(); selection.addRange(range);
    updateDocumentSelection();
    return documentSelection;
  }, { first, last, root });
}

const pointsBefore = (source, text) => Array.from(source.slice(0, source.indexOf(text))).length;

for (const [name, content, quote] of [
  ['emoji before', '😀 Alpha text', 'Alpha'],
  ['emoji inside', 'Lead A😀B tail', 'A😀B'],
  ['emoji after', 'Alpha 😀', 'Alpha'],
  ['supplementary scripts and symbols', '𠀀 𝛂 Alpha tail', 'Alpha'],
  ['flags and joined emoji', '🇵🇱 👩‍🔬 Alpha tail', '👩‍🔬 Alpha'],
  ['decomposed accents', '😀 CAFE\u0301 and café', 'CAFE\u0301'],
]) {
  test(`source selection and saved highlights use code points: ${name}`, async ({ page }) => {
    await openWorkspace(page);
    const start = pointsBefore(content, quote), end = start + Array.from(quote).length;
    const fact = { id: 901, highlight: quote, label: 'saved evidence', document_start: start,
      document_end: end, source_segments: [[start, end]] };
    const annotation = { id: 902, note: 'Saved note', document_start: start, document_end: end };
    const doc = { id: 900, name: 'unicode.txt', content, revision: 7, facts: [fact], annotations: [annotation] };
    await showDocument(page, doc);
    await expect(page.locator('.document-fact-extract')).toHaveText(quote);
    await expect(page.locator('.document-annotation')).toHaveText(quote);
    const selected = await selectText(page, quote);
    expect(selected).toMatchObject({ highlight: quote, integration_highlight: quote,
      document_start: start, document_end: end, document_revision: 7, source_segments: [[start, end]] });
    expect(await page.evaluate(() => JSON.stringify(selectedDocument))).toBe(JSON.stringify(doc));

    await page.locator('.document-annotate-button').click();
    await expect(page.locator('#annotation-source')).toHaveText(quote);
    await page.locator('#annotation-text').fill('New note');
    await page.route('**/api/documents/900/annotations', route => route.fulfill({
      status: 400, contentType: 'application/json', body: JSON.stringify({ error: 'Test stop' }),
    }));
    const request = page.waitForRequest(request => request.url().endsWith('/api/documents/900/annotations'));
    await page.locator('#annotation-save').click();
    expect((await request).postDataJSON()).toEqual({ note: 'New note', document_start: start,
      document_end: end, document_revision: 7, quote });
    await page.locator('#annotation-cancel').click();

    await selectText(page, quote);
    await page.route('**/api/integrations', route => route.fulfill({
      status: 400, contentType: 'application/json', body: JSON.stringify({ error: 'Test stop' }),
    }));
    const capture = page.waitForRequest(request => request.url().endsWith('/api/integrations'));
    await page.locator('.document-extract-button').click();
    expect((await capture).postDataJSON()).toMatchObject({ highlight: quote, document_start: start,
      document_end: end, document_revision: 7, source_segments: [[start, end]] });
  });
}

test('range converters reject surrogate interiors and preserve canonical API objects', async ({ page }) => {
  await openWorkspace(page);
  expect(await page.evaluate(() => {
    const source = '😀𠀀𝛂🇵🇱👩‍🔬e\u0301';
    const checks = Array.from({ length: Array.from(source).length + 1 }, (_, point) =>
      domOffsetToSource(source, sourceOffsetToDom(source, point)) === point);
    return { checks, bad: [domOffsetToSource(source, 1), sourceOffsetToDom(source, -1),
      sourceOffsetToDom(source, null), sourceOffsetToDom(source, 100)],
      empty: sourceRangeToDom(source, 0, 0) };
  })).toEqual({ checks: Array(11).fill(true), bad: [null, null, null, null], empty: null });
});

test('formatted sources and discontiguous selections retain code-point source segments', async ({ page }) => {
  await openWorkspace(page);
  const content = '😀 Alpha **bold𠀀** $𝛂$ omega 👩‍🔬 tail';
  await showDocument(page, { id: 900, name: 'unicode.md', content, revision: 2, facts: [], annotations: [] });
  const selected = await selectText(page, 'Alpha', 'tail');
  const [first, second] = selected.source_segments;
  expect(selected.integration_highlight).toBe('Alpha **bold𠀀**\n\nomega 👩‍🔬 tail');
  expect(Array.from(content).slice(...first).join('')).toBe('Alpha **bold𠀀**');
  expect(Array.from(content).slice(...second).join('')).toBe('omega 👩‍🔬 tail');
  const roundTrip = await page.evaluate(selected => {
    selectedDocument.facts = [{ id: 901, highlight: selected.integration_highlight,
      document_start: selected.document_start, document_end: selected.document_end,
      source_segments: selected.source_segments }];
    renderDocumentContent(document.querySelector('.document-preview'), selectedDocument);
    return [...document.querySelectorAll('.document-fact-extract')].map(mark => mark.textContent);
  }, selected);
  expect(roundTrip.join('')).toContain('bold𠀀');
  expect(roundTrip.join('')).toContain('omega 👩‍🔬 tail');
  expect(roundTrip.join('')).not.toContain('𝛂');
});

test('HTML entities and formatted spans map to exact immutable source text', async ({ page }) => {
  await openWorkspace(page);
  const content = '<p>😀 Alpha <strong>𠀀 bold</strong> &amp; &#x1F600; tail</p>';
  await showDocument(page, { id: 900, name: 'unicode.html', content, revision: 0, facts: [], annotations: [] });
  const selected = await selectText(page, 'Alpha', 'tail');
  expect(selected.highlight).toBe('Alpha <strong>𠀀 bold</strong> &amp; &#x1F600; tail');
  expect(Array.from(content).slice(selected.document_start, selected.document_end).join('')).toBe(selected.highlight);
  expect(selected.integration_highlight).toBe(selected.highlight);
});

test('working-document references and existing message metadata keep canonical ranges', async ({ page }) => {
  await openWorkspace(page);
  const content = '😀 Alpha tail', start = 2, end = 7;
  const message = { id: 'm1', role: 'user', content, references: [{ document_start: start,
    document_end: end, quote: 'Alpha' }], facts: [{ id: 903, highlight: 'Alpha', chat_start: start,
    chat_end: end, source_segments: [[start, end]] }], annotations: [{ id: 904, note: 'Message note',
    message_start: start, message_end: end }] };
  const chat = { id: 'c1', title: 'Unicode chat', agent_plugin_id: 'codex', messages: [message],
    document: { id: 900, name: 'workspace.md', content, revision: 3, facts: [], annotations: [] } };
  await page.evaluate(chat => {
    activeEntity = 'chats'; selectedChat = chat; selectedChatId = chat.id;
    selectedDocument = chat.document; entityPanel.hidden = false; renderChatDetail(chat);
  }, chat);
  await expect(page.locator('.chat-message-content .document-fact-extract')).toHaveText('Alpha');
  await expect(page.locator('.chat-message-content .document-annotation')).toHaveText('Alpha');
  await page.locator('.chat-reference-card').hover();
  expect(await page.locator('.chat-document-preview .is-reference-focus').count()).toBeGreaterThan(0);
  const selected = await selectText(page, 'Alpha');
  expect(selected).toMatchObject({ document_start: start, document_end: end, document_revision: 3 });
  await page.locator('.chat-reference-action').click();
  expect(await page.evaluate(() => pendingChatReferences)).toEqual([{ document_id: 900,
    document_start: start, document_end: end, document_revision: 3, quote: 'Alpha' }]);
  await page.evaluate(() => {
    const note = chatMessageDocument(selectedChat.messages[0]).annotations[0];
    openAnnotationDialog({ ...note, chat_message_id: selectedChat.messages[0].id });
  });
  await expect(page.locator('#annotation-source')).toHaveText('Alpha');
});

test('a graph action opens the exact existing chat-message source after emoji', async ({ page }) => {
  const content = '😀 Alpha tail';
  const fact = { id: 903, source: 'Unicode chat', label: 'chat evidence', highlight: 'Alpha',
    context: content, document_id: null, chat_id: 'c1', chat_message_id: 'm1', chat_start: 2,
    chat_end: 7, source_segments: [[2, 7]], integration_state: 'integrated' };
  const chat = { id: 'c1', title: 'Unicode chat', agent_plugin_id: 'codex',
    document: { id: 900, name: 'workspace.md', content: '', revision: 0, facts: [], annotations: [] },
    messages: [{ id: 'm1', role: 'assistant', content, facts: [fact], annotations: [], references: [] }] };
  await page.route('**/api/graph', route => route.fulfill({ status: 200, contentType: 'application/json',
    body: JSON.stringify({ nodes: [{ id: 903, label: 'chat evidence', facts: [{ id: 903 }],
      fact_edges: [], fact_count: 1, density: 0, degree: 0, position: { x: .4, y: .4 } }],
    edges: [], neighbours: 2, baseline: 0, cache: { mode: 'full', pairs: 0 } }) }));
  await page.route('**/api/citations/903', route => route.fulfill({ status: 200,
    contentType: 'application/json', body: JSON.stringify({ citation: fact }) }));
  await page.route('**/api/chats/c1', route => route.fulfill({ status: 200,
    contentType: 'application/json', body: JSON.stringify({ chat }) }));
  await openWorkspace(page);
  await page.locator('#nodes .node').filter({ hasText: 'chat evidence' }).click();
  await expect(page.locator('.chat-detail-title')).toHaveText('Unicode chat');
  await expect(page.locator('.chat-message-content .is-source-focus')).toHaveText('Alpha');
});


test('mismatching historical fact ranges do not highlight another source occurrence', async ({ page }) => {
  await openWorkspace(page);
  const content = '😀 Alpha Omega';
  await showDocument(page, { id: 900, name: 'unicode.txt', content, revision: 0,
    annotations: [], facts: [
      { id: 901, highlight: 'Alpha', document_start: 8, document_end: 13,
        source_segments: [[8, 13]] },
      { id: 902, highlight: 'Alpha', document_start: 3, document_end: 8 },
    ] });
  await expect(page.locator('.document-fact-extract')).toHaveCount(0);
  expect(await page.evaluate(() => selectedDocument.content)).toBe(content);
});
