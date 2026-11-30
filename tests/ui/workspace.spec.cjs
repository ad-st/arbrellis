const { test, expect } = require('@playwright/test');

async function openWorkspace(page, modelSetupStatus = null) {
  await page.route('**/api/model-setup', route => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify(modelSetupStatus || {
      profile: 'standard', ready: true, standard_ready: true, enhanced_ready: false,
      models: {
        qwen: { cached: true }, bge: { cached: true }, t5gemma: { cached: false },
      },
    }),
  }));
  await page.goto('/');
  await page.waitForFunction(() => window.__ARBRELLIS_READY__ === true);
}

test('loads the fixture graph and entity totals', async ({ page }) => {
  await openWorkspace(page);
  await expect(page.locator('#nodes .node')).toHaveCount(3);
  await expect(page.locator('[data-entity="facts"] [data-entity-count]')).toHaveText('2');
  await expect(page.locator('[data-entity="docs"] [data-entity-count]')).toHaveText('1');
  await expect(page.locator('[data-entity="chats"] [data-entity-count]')).toHaveText('0');
});

test('chooses among available agent providers when creating a chat', async ({ page }) => {
  await page.route('**/api/agent-plugins', route => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      plugins: [
        { id: 'codex', name: 'Codex', available: true },
        { id: 'company-agent', name: 'Company agent', available: true },
      ],
    }),
  }));
  await page.route('**/api/chats', route => {
    if (route.request().method() === 'POST') return route.fulfill({
      status: 400, contentType: 'application/json', body: JSON.stringify({ error: 'test stop' }),
    });
    return route.fulfill({
      status: 200, contentType: 'application/json', body: JSON.stringify({ chats: [], total: 0 }),
    });
  });
  await openWorkspace(page);
  await page.locator('[data-entity="chats"]').click();
  await expect(page.locator('#drawer-add-fact')).toHaveText('New chat');
  await page.locator('#drawer-add-fact').click();
  await expect(page.locator('#provider-dialog')).toBeVisible();
  const requestPromise = page.waitForRequest(request => (
    request.url().endsWith('/api/chats') && request.method() === 'POST'
  ));
  await page.getByRole('button', { name: /Company agent/ }).click();
  const request = await requestPromise;
  expect(request.postDataJSON()).toEqual({ agent_plugin_id: 'company-agent' });
});

test('opens workspace data and explains browser update limitations', async ({ page }) => {
  await openWorkspace(page);
  await page.locator('#data').click();
  await expect(page.locator('#data-dialog')).toBeVisible();
  await expect(page.locator('#data-dialog')).toContainText('Export .arbrellis');
  await expect(page.locator('#update-status')).toHaveText(
    'Update checks are available in the desktop application.',
  );
});

test('offers restart after a managed source update is discovered', async ({ page }) => {
  await page.addInitScript(() => {
    window.arbrellisDesktop = {
      getUpdateStatus: async () => ({
        state: 'available', canInstall: true, latestVersion: '0.1.2',
        releaseUrl: 'https://github.com/ad-st/arbrellis/releases/tag/v0.1.2',
        message: 'Arbrellis 0.1.2 is ready to install.',
      }),
      installUpdate: async () => ({ started: true, version: '0.1.2' }),
    };
  });
  await openWorkspace(page);
  await page.locator('#data').click();
  await expect(page.locator('#update-status')).toHaveText('Arbrellis 0.1.2 is ready to install.');
  await expect(page.locator('#update-install')).toBeVisible();
  await expect(page.locator('#data')).toHaveAttribute('data-update-available', 'true');
  await page.locator('#update-install').click();
  await expect(page.locator('#update-status')).toHaveText('Arbrellis 0.1.2 is ready. Restarting…');
});

test('opens, resizes, and closes the facts drawer', async ({ page }) => {
  await openWorkspace(page);
  const facts = page.locator('[data-entity="facts"]');
  await facts.click();
  await expect(page.locator('#entity-panel')).toHaveAttribute('data-width-tier', '1');
  await expect(page.locator('.fact-list-button')).toHaveCount(2);
  await facts.click();
  await expect(page.locator('#entity-panel')).toHaveAttribute('data-width-tier', '2');
  await page.locator('#entity-panel').click({ button: 'right' });
  await expect(page.locator('#entity-panel')).toBeHidden();
});

test('opens a document with extracted passages', async ({ page }) => {
  await openWorkspace(page);
  await page.locator('[data-entity="docs"]').click();
  await page.getByRole('button', { name: /transformer-notes\.md/ }).click();
  await expect(page.locator('.document-detail-title')).toHaveText('transformer-notes.md');
  await expect(page.locator('.document-preview')).toContainText('Causal attention');
  await expect(page.locator('.document-fact-extract')).toHaveCount(2);
});

test('opens a single-fact graph node in the fact editor', async ({ page }) => {
  await openWorkspace(page);
  await page.locator('#nodes .node').filter({ hasText: 'residual streams' }).click();
  await expect(page.locator('.fact-detail-label')).toHaveText('residual streams');
  await expect(page.locator('.fact-editor')).toHaveValue(/preserve information/);
});

test('renames a fact label using the structured server response', async ({ page }) => {
  await page.route('**/api/citations/labels', async route => {
    const request = route.request();
    expect(request.method()).toBe('PATCH');
    const payload = request.postDataJSON();
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        citations: payload.citation_ids.map(id => ({ id, label: payload.label, label_locked: true })),
      }),
    });
  });
  await openWorkspace(page);
  await page.locator('#nodes .node').filter({ hasText: 'residual streams' }).dblclick();
  await expect(page.locator('#label-dialog')).toBeVisible();
  await page.locator('#label-text').fill('residual pathways');
  await page.getByRole('button', { name: 'Rename' }).click();
  await expect(page.locator('#label-dialog')).toBeHidden();
});

test('opens and cancels the add-fact dialog without invoking models', async ({ page }) => {
  await openWorkspace(page);
  await page.locator('#graph').dblclick({ position: { x: 60, y: 420 } });
  await expect(page.locator('#fact-dialog')).toBeVisible();
  await page.locator('#fact-text').fill('A disposable UI test fact.');
  await page.keyboard.press('Escape');
  await expect(page.locator('#fact-dialog')).toBeHidden();
});

test('explains model downloads before the first integration and preserves the fact', async ({ page }) => {
  await openWorkspace(page, {
    profile: 'standard', ready: false, standard_ready: false, enhanced_ready: false,
    models: {
      qwen: { cached: false }, bge: { cached: false }, t5gemma: { cached: false },
    },
  });
  await expect(page.locator('#model-setup-dialog')).toBeVisible();
  await page.locator('#model-setup-cancel').click();
  await page.locator('#graph').dblclick({ position: { x: 60, y: 420 } });
  await page.locator('#fact-text').fill('KV caching reuses earlier attention states.');
  await page.locator('#fact-submit').click();

  await expect(page.locator('#model-setup-dialog')).toBeVisible();
  await expect(page.locator('#model-setup-dialog')).toContainText('About 3 GB');
  await page.locator('#model-setup-cancel').click();
  await expect(page.locator('#fact-dialog')).toBeVisible();
  await expect(page.locator('#fact-text')).toHaveValue('KV caching reuses earlier attention states.');
});

test('shows live bytes, speed, elapsed time, and progress during model setup', async ({ page }) => {
  await page.route('**/api/model-setup', route => {
    if (route.request().method() === 'POST') return route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ id: 'setup-1', state: 'queued' }),
    });
    return route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        profile: 'standard', ready: false, standard_ready: false, enhanced_ready: false,
        models: {
          qwen: { cached: false }, bge: { cached: false }, t5gemma: { cached: false },
        },
      }),
    });
  });
  await page.route('**/api/model-setup/jobs/setup-1', route => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({
      id: 'setup-1', state: 'running',
      stages: { qwen: 'running', bge: 'queued', t5gemma: 'disabled' },
      progress: {
        qwen: {
          downloaded_bytes: 420_000_000, total_bytes: 1_250_000_000,
          bytes_per_second: 5_200_000, elapsed_seconds: 12,
          phase: 'downloading', total_is_estimate: true,
        },
      },
    }),
  }));
  await page.goto('/');
  await page.waitForFunction(() => window.__ARBRELLIS_READY__ === true);
  await page.locator('#model-setup-submit').click();
  await expect(page.locator('[data-setup-stage="qwen"]')).toHaveText('Downloading');
  await expect(page.locator('[data-setup-transfer="qwen"]')).toContainText(
    '420 MB of ~1.25 GB · 5.20 MB/s · 12s',
  );
  await expect(page.locator('[data-setup-meter="qwen"]')).toHaveJSProperty('value', 0.336);
});

test('keeps empty graph gestures available beneath the empty-state message', async ({ page }) => {
  let initialGraph = true;
  await page.route('**/api/graph', route => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify(initialGraph ? {
      nodes: [], edges: [], neighbours: 2, baseline: 0,
      cache: { mode: 'full', pairs: 0 },
    } : {
      nodes: [{
        id: 99, label: 'first concept', facts: [{ id: 99 }], fact_edges: [],
        fact_count: 1, density: 0, degree: 0, position: null,
      }],
      edges: [], neighbours: 2, baseline: 0, cache: { mode: 'full', pairs: 0 },
    }),
  }));
  await openWorkspace(page);
  await expect(page.locator('.empty')).toHaveText('No stored passages yet.');

  await page.locator('[data-entity="facts"]').click();
  await expect(page.locator('#entity-panel')).toBeVisible();
  await page.locator('#graph').click({ button: 'right', position: { x: 500, y: 400 } });
  await expect(page.locator('#entity-panel')).toBeHidden();

  await page.locator('#graph').dblclick({ position: { x: 500, y: 400 } });
  await expect(page.locator('#fact-dialog')).toBeVisible();
  await page.keyboard.press('Escape');

  initialGraph = false;
  await page.evaluate(() => refreshGraphFromServer());
  await expect(page.locator('.empty')).toHaveCount(0);
  await expect(page.locator('#nodes .node')).toHaveCount(1);
});
