// Run in a real browser on the app page, for example:
// agent-browser --session <session> eval "$(< tests/ui_project_menu_dom_test.js)"
(() => {
  const check = (condition, message) => { if (!condition) throw new Error(message); };
  configCache = {projects: [{id: 'dom-test', name: 'DOM test'}]};
  currentProjectId = 'dom-test';
  fullState = {queue: [], workers: [], results: [{id: 'reply', project_id: 'dom-test'}], working_by_project: {'dom-test': false}};
  unreadReplies.ids.delete('reply');
  renderProjectMenu();
  const menu = document.getElementById('project-menu');
  menu.classList.remove('hidden');
  const row = menu.querySelector('.project-item');
  const indicator = row.querySelector('.project-activity-indicator');
  row.focus();
  function assertState(state, label) {
    check(indicator.dataset.state === state, 'Incorrect indicator state');
    check(row.getAttribute('aria-label') === label, 'Incorrect accessible name');
    check(document.activeElement === row, 'Menu item lost focus');
    check(menu.querySelector('.project-item') === row, 'Menu item was replaced');
    const core = getComputedStyle(indicator, '::after');
    const halo = getComputedStyle(indicator, '::before');
    check((core.content !== 'none') === (state !== 'idle'), 'Incorrect core visibility');
    check((halo.content !== 'none') === (state === 'both'), 'Incorrect halo visibility');
    const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
    check((core.animationName === 'pulse') === (state === 'working' && !reduced), 'Incorrect core animation');
    check((halo.animationName === 'pulse') === (state === 'both' && !reduced), 'Incorrect halo animation');
    if (reduced && state === 'working') check(core.opacity === '0.7', 'Incorrect reduced-motion opacity');
  }
  assertState('idle', 'DOM test');
  fullState.working_by_project['dom-test'] = true;
  updateProjectMenuIndicators();
  assertState('working', 'DOM test, working');
  unreadReplies.ids.add('reply');
  updateProjectMenuIndicators();
  assertState('both', 'DOM test, working, new reply');
  fullState.working_by_project['dom-test'] = false;
  updateProjectMenuIndicators();
  assertState('unread', 'DOM test, new reply');
  unreadReplies.ids.delete('reply');
  updateProjectMenuIndicators();
  assertState('idle', 'DOM test');
  return 'Project menu real DOM regression passed';
})()
