// dsh-go native plugin: Dawnfold Today panel.
//
// Host half only. `package.json` -> `dshGo` declares the panel; this module
// registers it through the documented `ctx.dshGo` API. On hosts without the
// dsh-go bridge the inject callback never runs and the plugin does nothing.
// The CLI runs on this same host with the fixed argv ["today", "--json"].

import { createRunner, resolveBinary } from './runner.js';
import { createPortableFileRunner, resolveEditionFile } from './local.js';
import { createTodayService } from './service.js';
import { todayView } from './view.js';

export const name = 'dsh-go-plugin-dawnfold-today';
export const PANEL_ID = 'today';

export function apply(ctx, options = {}) {
  if (!ctx || typeof ctx.inject !== 'function') return;
  const settings = options && typeof options === 'object' ? options : {};
  const configured = settings.binary !== undefined ? settings.binary : process.env.DAWNFOLD_BIN;
  const editionFile = resolveEditionFile(
    settings.editionFile !== undefined ? settings.editionFile : process.env.DAWNFOLD_EDITION_FILE,
  );
  const binary = editionFile ? '' : resolveBinary(configured);

  ctx.inject(['dshGo'], (inner) => {
    const dshGo = inner && inner.dshGo ? inner.dshGo : inner;
    if (!dshGo || typeof dshGo.panel !== 'function') return;

    const runner = editionFile
      ? createPortableFileRunner({ file: editionFile, read: settings.readFile })
      : createRunner({ binary, exec: settings.exec });
    const service = createTodayService({ runner, now: settings.now });

    dshGo.panel(PANEL_ID, {
      view: (scope, caps) => todayView(scope, caps),
      data: (scope, emit, caps) => service.subscribe(emit),
      actions: {
        refresh: () => {
          service.refresh();
        },
        open: (scope, event) => service.linkFor(event && event.value),
      },
    });

    const owner = inner && typeof inner.effect === 'function' ? inner : ctx;
    if (typeof owner.effect === 'function') {
      owner.effect(() => () => service.dispose());
    }
  });
}
