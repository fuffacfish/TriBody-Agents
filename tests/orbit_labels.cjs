const assert = require('node:assert/strict');
const src = require('node:fs').readFileSync(require.resolve('../web/orbit.js'), 'utf8');
const lines = new Function(src.slice(src.indexOf('function activityLines('),
  src.indexOf('function renderLabels(')) + 'return activityLines;')();
assert.deepEqual(lines({id: 'advisor'}, 'zh'), []);
assert.deepEqual(lines({id: 'hub', active_conversation_count: null}, 'zh'), ['活跃对话 —']);
assert.deepEqual(lines({id: 'hub', active_conversation_count: 0}, 'en'), ['Active chats 0']);
const exec = {id: 'executor', active_session_count: 2, executing_task_count: 1, active_efforts: ['low', 'high']};
assert.deepEqual(lines(exec, 'zh'), ['思考 低/高', '执行任务 1']);
assert.equal(lines({...exec, active_efforts: []}, 'en')[0], 'Effort —');
const project = new Function(src.slice(src.indexOf('function executorNode('),
  src.indexOf('function activityLines(')) + 'return executorNode;')();
const snapshot = {
  tasks: [{task_id: 'T1', title: '<test>', active_run_id: 'RUN-1', status: 'in_progress'},
    {task_id: 'T2', title: 'idle', status: 'in_progress'}],
  sessions: [{role: 'executor', status: 'running', session_id: 'RUN-1'},
    {role: 'executor', status: 'done', task_id: 'T2'}],
};
assert.deepEqual(project(exec, snapshot).titles, ['<test>']);
assert.deepEqual(project(exec, {...snapshot, task_details_hidden: true}).titles, []);
const fallback = project({id: 'executor', satellites: [{task_id: 'T1'}, {task_id: 'T1'}]});
assert.deepEqual(fallback.titles, ['T1']);
assert.equal(fallback.executing_task_count, 1);
assert.equal(project({active_session_count: 2}, {tasks: snapshot.tasks}).executing_task_count, 2);
assert.equal(project({satellites: [{task_id: 'T1'}]}, {
  tasks: [{task_id: 'T1', status: 'done'}]
}).executing_task_count, 0);
const idle = project({...exec, executing_task_count: 0}, snapshot);
assert.deepEqual(idle.titles, []);
assert.deepEqual(lines(idle, 'en'), ['Effort —', 'Running tasks 0']);
assert.deepEqual(lines(idle, 'zh'), ['思考 —', '执行任务 0']);
const planner = src.slice(src.indexOf('const labelLayout ='), src.indexOf('function draw(now)'));
const extended = {...exec, active_efforts: ['xhigh', 'max', 'unknown']};
assert.equal(lines(extended, 'zh')[0], '思考 超高/最高/—');
assert.equal(lines(extended, 'en')[0], 'Effort xhigh/max/—');
function scene() {
  const points = ['hub', 'advisor', 'executor'].map((id, i) =>
    ({ id, x: 300, y: 100 + i * 140, r: 10 }));
  const sizes = Object.fromEntries(points.map(p => [p.id, { w: 80, h: 32 }]));
  const run = new Function('points', 'nodeSizes', 'let paused;' + planner +
    'return (now, stop, reset) => { if (reset) labelLayout.clear(); paused = stop; return layoutLabels(800, now); };'
  )(points, sizes);
  function frame(...args) {
    const boxes = run(...args);
    for (const { p, tx, ty, opacity } of boxes) {
      assert.equal(ty + 16, p.y);
      const gap = p.id === 'executor' ? 21 : 14;
      assert.equal(tx < p.x ? p.x - p.r - (tx + sizes[p.id].w) : tx - (p.x + p.r), gap);
      assert.ok(opacity >= 0 && opacity <= 1);
    }
    assert.ok(boxes.filter(b => b.opacity < 1).length <= 1);
    return boxes;
  }
  return { points, frame };
}

{
  const { points: [hub], frame } = scene();
  assert.deepEqual(frame(0).map(b => [b.tx, b.opacity]), [[196, 1], [324, 1], [331, 1]]);
  hub.x = 114;
  for (let t = 0; t <= 240; t += 10) {
    hub.y++;
    hub.x += 0.25;
    hub.r = 10 + t % 3;
    const { tx, opacity } = frame(100 + t)[0];
    assert.equal(tx, t < 100 ? hub.x - hub.r - 94 : hub.x + hub.r + 14);
    const u = t < 100 ? 1 - t / 100 : (t - 100) / 140;
    assert.ok(Math.abs(opacity - u * u * (3 - 2 * u)) < 1e-9);
  }
  for (let t = 350; t < 900; t += 10) {
    hub.x = 125 + Math.sin(t);
    assert.equal(frame(t)[0].opacity, 1);
  }
}
{
  const { points: [hub], frame } = scene();
  hub.x = 148;
  frame(0);
  hub.x = 144; // 40px clear, closing at 0.25px/ms.
  frame(16);
  assert.equal(frame(66)[0].opacity, 0.5);
  assert.equal(frame(76, true)[0].opacity, 1);
  assert.equal(frame(86)[0].opacity, 1);
}
{
  const { points, frame } = scene();
  const [, advisor, executor] = points;
  advisor.x = 740;
  executor.x = 160;
  frame(0);
  advisor.x = 376;
  advisor.y = executor.y;
  points.reverse();
  frame(500);
  assert.deepEqual(frame(550).map(b => b.opacity), [1, 1, 0.5]);
  assert.deepEqual(frame(740).map(b => b.tx), [196, 272, 49]);
}
{
  const { points: [hub, advisor, executor], frame } = scene();
  frame(0);
  advisor.x = 422;
  advisor.y = executor.y;
  frame(500);
  assert.equal(frame(740)[2].tx, 189);
  hub.x = 60;
  advisor.x = 740;
  advisor.y = 240;
  for (let t = 900; t <= 1380; t += 10) frame(t);
  assert.deepEqual(frame(1390).slice(0, 2).map(b => [b.tx, b.opacity]), [[84, 1], [636, 1]]);
  hub.x = 750;
  frame(1500);
  assert.equal(frame(1550)[0].opacity, 0.5);
  hub.x = 300;
  assert.equal(frame(1560, false, true)[0].opacity, 1);
}
{
  const { points: [hub], frame } = scene();
  frame(0);
  for (let t = 16; t <= 480; t += 16) {
    hub.x = t % 32 ? 50 : 750;
    frame(t);
  }
  for (let t = 496; t <= 1104; t += 16) frame(t);
  assert.deepEqual(frame(1120).map(b => b.opacity), [1, 1, 1]);
  assert.equal(frame(1136)[0].tx, 646);
}
console.log('orbit labels passed');
