import {describe, it} from 'node:test';
import assert from 'node:assert/strict';
import {createAdminHttpBridge, executeMcpHandoff} from './bridge-mcp.ts';
import {initUiI18n} from './i18n/index.ts';

describe('executeMcpHandoff', () => {
  it('returns direct-create result and never calls sendHostMessage on success', async () => {
    initUiI18n('zh-CN');
    const calls: Array<{name: string; args: Record<string, unknown>}> = [];
    let sent = 0;

    const result = await executeMcpHandoff(
      {
        callServerTool: async <T>(name: string, args: Record<string, unknown>): Promise<T> => {
          calls.push({name, args});
          return {
            ok: true,
            conversation_id: 'conv-123',
            project_id: 'proj-alpha',
            target_project_label: 'alpha',
          } as T;
        },
        sendHostMessage: async () => {
          sent += 1;
        },
      },
      'run-1',
      'accept run-1',
      {
        isSameWorkspace: false,
        targetProjectLabel: 'alpha-hint',
        hostProjectLabel: 'beta',
      },
    );

    assert.equal(calls.length, 1);
    assert.equal(calls[0].name, 'app_create_acceptance_session');
    assert.deepEqual(calls[0].args, {run_id: 'run-1', prompt: 'accept run-1'});
    assert.equal(sent, 0);
    assert.equal(result.ok, true);
    assert.equal(result.conversationId, 'conv-123');
    assert.equal(result.projectId, 'proj-alpha');
    assert.equal(result.targetProjectLabel, 'alpha');
    assert.equal(result.workspaceMismatch, undefined);
    assert.match(result.message ?? '', /alpha/);
    assert.match(result.message ?? '', /conv-123/);

    initUiI18n('en');
    const enResult = await executeMcpHandoff(
      {
        callServerTool: async <T>(): Promise<T> =>
          ({
            ok: true,
            conversation_id: 'conv-456',
            project_id: 'proj-alpha',
            target_project_label: 'alpha',
          }) as T,
        sendHostMessage: async () => {
          sent += 1;
        },
      },
      'run-1',
      'accept run-1',
    );
    assert.equal(enResult.ok, true);
    assert.match(enResult.message ?? '', /alpha/);
    assert.match(enResult.message ?? '', /conv-456/);
    assert.equal(sent, 0);
  });

  it('falls back to sendHostMessage when direct creation fails in the same workspace', async () => {
    initUiI18n('zh-CN');
    const sentPrompts: string[] = [];

    const fromFalse = await executeMcpHandoff(
      {
        callServerTool: async <T>(): Promise<T> =>
          ({
            ok: false,
            reason: 'project_id_unresolved',
            error: 'missing project id',
          }) as T,
        sendHostMessage: async (prompt) => {
          sentPrompts.push(prompt);
        },
      },
      'run-2',
      'prompt-same',
      {isSameWorkspace: true},
    );

    assert.equal(fromFalse.ok, true);
    assert.deepEqual(sentPrompts, ['prompt-same']);
    assert.match(fromFalse.message ?? '', /验收会话/);

    const fromThrow = await executeMcpHandoff(
      {
        callServerTool: async () => {
          throw new Error('LS offline');
        },
        sendHostMessage: async (prompt) => {
          sentPrompts.push(prompt);
        },
      },
      'run-2',
      'prompt-throw',
      {isSameWorkspace: true},
    );

    assert.equal(fromThrow.ok, true);
    assert.deepEqual(sentPrompts, ['prompt-same', 'prompt-throw']);
  });

  it('blocks sendHostMessage and returns workspaceMismatch on cross-workspace failure', async () => {
    initUiI18n('zh-CN');
    let sent = 0;

    const unresolved = await executeMcpHandoff(
      {
        callServerTool: async <T>(): Promise<T> =>
          ({
            ok: false,
            reason: 'project_id_unresolved',
            target_project_label: 'target-app',
            error: 'raw backend error',
          }) as T,
        sendHostMessage: async () => {
          sent += 1;
        },
      },
      'run-3',
      'prompt-cross',
      {
        isSameWorkspace: false,
        targetWorkspace: '/ws/target-app',
        hostProjectLabel: 'host-app',
      },
    );

    assert.equal(sent, 0);
    assert.equal(unresolved.ok, false);
    assert.equal(unresolved.workspaceMismatch, true);
    assert.equal(unresolved.reason, 'project_id_unresolved');
    assert.equal(unresolved.targetProjectLabel, 'target-app');
    assert.match(unresolved.message ?? '', /target-app/);
    assert.match(unresolved.message ?? '', /host-app/);
    assert.match(unresolved.message ?? '', /project_id/);

    initUiI18n('en');
    const unreachable = await executeMcpHandoff(
      {
        callServerTool: async () => {
          throw new Error('ECONNREFUSED');
        },
        sendHostMessage: async () => {
          sent += 1;
        },
      },
      'run-4',
      'prompt-cross-2',
      {
        targetProjectLabel: 'other-repo',
        hostProjectLabel: 'current-repo',
      },
    );

    assert.equal(sent, 0);
    assert.equal(unreachable.ok, false);
    assert.equal(unreachable.workspaceMismatch, true);
    assert.equal(unreachable.reason, 'ls_unreachable');
    assert.match(unreachable.message ?? '', /other-repo/);
    assert.match(unreachable.message ?? '', /current-repo/);
    assert.match(unreachable.message ?? '', /unreachable/i);
  });

  it('skips backend direct creation when allowHostFallback is true and reports sendHostMessage errors', async () => {
    initUiI18n('en');
    let serverCalls = 0;
    const sentPrompts: string[] = [];

    const okResult = await executeMcpHandoff(
      {
        callServerTool: async <T>(): Promise<T> => {
          serverCalls += 1;
          return {ok: true, conversation_id: 'should-not-use'} as T;
        },
        sendHostMessage: async (prompt) => {
          sentPrompts.push(prompt);
        },
      },
      'run-5',
      'force-prompt',
      {allowHostFallback: true},
    );

    assert.equal(serverCalls, 0);
    assert.deepEqual(sentPrompts, ['force-prompt']);
    assert.equal(okResult.ok, true);

    const failResult = await executeMcpHandoff(
      {
        callServerTool: async <T>(): Promise<T> => {
          serverCalls += 1;
          return {ok: false} as T;
        },
        sendHostMessage: async () => {
          throw new Error('host denied');
        },
      },
      'run-5',
      'force-prompt',
      {allowHostFallback: true},
    );

    assert.equal(serverCalls, 0);
    assert.equal(failResult.ok, false);
    assert.match(failResult.message ?? '', /host denied/);
  });
});

describe('createAdminHttpBridge app_create_acceptance_session', () => {
  it('maps app_create_acceptance_session to POST /api/runs/{run_id}/acceptance-session', async () => {
    const origFetch = globalThis.fetch;
    const requests: Array<{url: string; method: string; body?: string; csrf?: string | null}> = [];

    globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      const headers = new Headers(init?.headers);
      requests.push({
        url,
        method,
        body: typeof init?.body === 'string' ? init.body : undefined,
        csrf: headers.get('X-CSRF-Token'),
      });
      if (url.startsWith('/api/state')) {
        return new Response(JSON.stringify({csrf_token: 'csrf-abc'}), {
          status: 200,
          headers: {'Content-Type': 'application/json'},
        });
      }
      return new Response(
        JSON.stringify({
          ok: true,
          conversation_id: 'conv-http-1',
          project_id: 'proj-http',
          target_project_label: 'demo',
        }),
        {
          status: 200,
          headers: {'Content-Type': 'application/json'},
        },
      );
    }) as typeof fetch;

    try {
      const bridge = createAdminHttpBridge(null);
      const res = await bridge.callTool<Record<string, unknown>>('app_create_acceptance_session', {
        run_id: 'run/with space',
        prompt: 'verify this run',
      });
      assert.equal(res.ok, true);
      assert.equal(res.conversation_id, 'conv-http-1');
      assert.equal(requests.length, 2);
      assert.equal(requests[1].method, 'POST');
      assert.equal(requests[1].url, '/api/runs/run%2Fwith%20space/acceptance-session');
      assert.equal(requests[1].csrf, 'csrf-abc');
      assert.deepEqual(JSON.parse(requests[1].body ?? '{}'), {prompt: 'verify this run'});
    } finally {
      globalThis.fetch = origFetch;
    }
  });
});
