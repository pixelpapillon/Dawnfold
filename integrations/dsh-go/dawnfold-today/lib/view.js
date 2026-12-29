// The Today panel view. Fixed structure in protocol view v1; all changing text
// arrives through data bindings, so the bridge only pushes data patches.

export function todayView() {
  return {
    v: 1,
    type: 'stack',
    title: 'Dawnfold Today',
    children: [
      { type: 'text', text: { $: 'data.heading' } },
      { type: 'text', text: { $: 'data.status' }, tone: 'muted' },
      { type: 'list', items: { $: 'data.rows' } },
      {
        type: 'actions',
        items: [{ label: 'Refresh', action: 'refresh', icon: 'refresh', style: 'plain' }],
      },
    ],
  };
}
