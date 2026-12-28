import {useEffect, useRef} from 'react';

// Keep the selected action and its evidence together, even in a long review list.
export default function useCashActionFocus(selection) {
  const title = useRef(null);
  const trigger = useRef(null);
  function showForm() {
    if (!title.current) return;
    title.current.focus({preventScroll:true});
    title.current.scrollIntoView({block:'center'});
  }
  useEffect(() => { if (selection) showForm(); }, [selection]);
  return {
    titleProps: {ref:title, tabIndex:-1},
    triggerProps: (expanded, open) => ({
      ref: expanded ? trigger : null,
      'aria-expanded': !!expanded,
      onClick: expanded ? showForm : open,
    }),
    restore: () => trigger.current?.focus(),
  };
}
