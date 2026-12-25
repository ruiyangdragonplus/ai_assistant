#!/usr/bin/env node
'use strict';
/**
 * 跑 assistant/ 下的 Python 测试：
 *   node scripts/test-assistant.js                      全部
 *   node scripts/test-assistant.js -p "test_xxx*.py"    只跑匹配的文件（参数原样交给 unittest discover）
 *
 * 和产品运行时保持一致的两件事，少了哪件结果都会和线上不一样：
 *   1. Python 开 UTF-8 模式（PYTHONUTF8=1）。桌面端就是这样启动助手后台的；系统默认编码不是 UTF-8 的机器上
 *      不开的话，凡是要读 git 输出的测试都会因为解码失败而报错。
 *   2. 数据目录（CSM_ASSISTANT_DATA）指到新建的临时目录，不碰真实数据。
 *
 * 找 Python 的顺序：环境变量 CSM_TEST_PYTHON 指定的可执行文件 → 与桌面端相同的探测（detectPython）→
 * 经系统 shell 找 python / python3（有的版本管理器只提供脚本形式的入口，不经 shell 启动不了）。
 */
const { spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const ROOT = path.resolve(__dirname, '..');
const MIN = [3, 10];
const PROBE = 'import sys; print(sys.version_info[0], sys.version_info[1])';

function versionOk(out) {
  const [major, minor] = String(out || '').trim().split(/\s+/).map(Number);
  return major > MIN[0] || (major === MIN[0] && minor >= MIN[1]);
}

function findPython() {
  const forced = process.env.CSM_TEST_PYTHON;
  if (forced) return { bin: forced, prefix: [], shell: false, how: 'CSM_TEST_PYTHON' };
  try {
    const py = require('../electron/assistant-host').detectPython();
    if (py.available) return { bin: py.bin, prefix: py.prefixArgs, shell: false, how: '与桌面端相同的探测' };
  } catch (_) { /* 桌面端模块加载不了时走下面的兜底 */ }
  for (const name of ['python', 'python3']) {
    const r = spawnSync(`${name} -c "${PROBE}"`, { shell: true, encoding: 'utf8', windowsHide: true });
    if (r.status === 0 && versionOk(r.stdout)) return { bin: name, prefix: [], shell: true, how: '经系统 shell' };
  }
  return null;
}

// 经 shell 启动时参数要自己加引号；只含普通字符的不加
const quote = a => (/^[\w@%+=:,./\\-]+$/.test(a) ? a : `"${String(a).replace(/"/g, '\\"')}"`);

function main() {
  const py = findPython();
  if (!py) {
    console.error(`[test-assistant] 没有找到 Python ${MIN.join('.')}+。可以用环境变量 CSM_TEST_PYTHON 指定可执行文件的路径。`);
    process.exit(1);
  }
  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'assistant-test-'));
  const env = { ...process.env, PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8', CSM_ASSISTANT_DATA: dataDir };
  const args = [...py.prefix, '-m', 'unittest', 'discover', '-s', 'assistant/tests', ...process.argv.slice(2)];
  console.log(`[test-assistant] Python：${py.bin}（${py.how}）；数据目录：${dataDir}`);
  const opt = { cwd: ROOT, env, stdio: 'inherit', windowsHide: true };
  const r = py.shell
    ? spawnSync([py.bin, ...args].map(quote).join(' '), { ...opt, shell: true })
    : spawnSync(py.bin, args, opt);
  try { fs.rmSync(dataDir, { recursive: true, force: true }); } catch (_) { /* 临时目录删不掉不影响结果 */ }
  if (r.error) {
    console.error(`[test-assistant] 启动 Python 失败：${r.error.message}`);
    process.exit(1);
  }
  process.exit(r.status === null ? 1 : r.status);
}

main();
