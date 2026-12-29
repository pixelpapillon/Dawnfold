// A scripted stand-in for child_process.execFile used by the offline tests.
//
// script may be an array (one step per call) or a function (call) -> step.
// A step can be:
//   'pending'                                  never answers until call.reply()
//   'text'                                     succeeds with that stdout string
//   { error, stdout?, stderr? }                answers with the given result
//   (call) => void                             custom synchronous step

export function makeFakeExec(script) {
  const calls = [];

  function exec(file, args, options, callback) {
    const index = calls.length;
    const call = {
      index,
      file,
      args: Array.from(args),
      options,
      callback,
      settled: false,
      killed: false,
      reply(error = null, stdout = '', stderr = '') {
        if (call.settled) return;
        call.settled = true;
        callback(error, stdout, stderr);
      },
    };
    calls.push(call);

    const child = {
      kill() {
        call.killed = true;
      },
    };

    if (call.killed) return child;
    const step = typeof script === 'function' ? script(call) : script[index];
    if (step === 'pending') return child;

    queueMicrotask(() => {
      if (call.settled || call.killed) return;
      if (typeof step === 'function') {
        step(call);
        return;
      }
      if (step && typeof step === 'object' && ('error' in step || 'stdout' in step)) {
        call.reply(step.error ?? null, step.stdout ?? '', step.stderr ?? '');
        return;
      }
      if (typeof step === 'string') {
        call.reply(null, step, '');
        return;
      }
      call.reply(Object.assign(new Error('no scripted reply'), { code: 'ENOENT' }));
    });

    return child;
  }

  exec.calls = calls;
  return exec;
}
