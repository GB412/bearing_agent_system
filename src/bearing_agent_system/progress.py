"""Optional observational callbacks and a small thread-safe terminal progress display."""
import sys
import threading
import warnings
from collections.abc import Callable
from time import perf_counter

ProgressCallback = Callable[[dict], None]

STAGES = {
    'conversation': '需求 Agent · 理解本轮消息',
    'admission': '总控 · 检查需求和本机资源',
    'supervisor': '总控 · 等待模型决策',
    'design': '设计 Agent · 参数空间和几何粗筛',
    'optimization': '优化 Agent · 数值搜索和邻点复核',
    'validation': '校核 Agent · 汇总证据，等待模型分析',
    'finish': '总控 · 汇总结果',
}
REASONS = {
    'BUDGET_EXHAUSTED': '达到计算预算上限',
    'CONFIGURED_SPACE_EXHAUSTED': '配置空间已全部计算',
    'STABLE_SHORTLIST': '推荐清单稳定，提前结束',
    'NO_NEW_CANDIDATES': '当前搜索没有新的可计算候选',
    'SEARCH_STOPPED': '搜索结束', 'ERROR': '执行异常停止，保留已有证据',
}


def emit_progress(callback: ProgressCallback | None, event: str, **data):
    """A failed observer must not change numerical execution or trigger a retry."""
    if callback is not None:
        try:
            callback({'event': event, **data})
        except Exception as exc:
            warnings.warn(f'Progress observer unavailable: {type(exc).__name__}',
                          RuntimeWarning, stacklevel=2)


class CLIProgress:
    """One display thread; computation threads only update a small snapshot."""
    def __init__(self, stream=None, *, interval=1.0, plain_interval=5.0, clock=perf_counter):
        self.stream = stream if stream is not None else sys.stdout
        self.terminal = self.stream.isatty()
        self.interval, self.plain_interval, self.clock = interval, plain_interval, clock
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.snapshot = {}
        self.pending = []
        self.started = self.stage_started = self.last_receipt = self.clock()
        self.last_print = self.started
        self.width = 0
        self.thread = None

    def __enter__(self):
        self.thread = threading.Thread(target=self._loop, name='cli-progress', daemon=True)
        self.thread.start()
        return self

    def __exit__(self, kind, value, traceback):
        self.stop.set()
        if self.thread:
            self.thread.join()
        with self.lock:
            self._flush_pending()
            self._clear()
            self._line(('本轮中断' if kind else '本轮结束') +
                       f' · 总用时 {self.clock() - self.started:.1f}s')
        return False

    def __call__(self, update):
        with self.lock:
            event = update['event']
            if event == 'stage':
                self.snapshot['stage'] = update['stage']
                self.stage_started = self.clock()
                if update['stage'] == 'optimization':
                    self.last_receipt = self.clock()
                self.pending.append(STAGES.get(update['stage'], update['stage']))
            if event == 'receipt_saved':
                self.last_receipt = self.clock()
            self.snapshot.update(update)
            if event == 'stage_completed':
                self.pending.append(STAGES.get(update['stage'], update['stage']) +
                                    ' · ' + update['stage_status'])
            if event == 'message':
                self.pending.append(update['message'])
            elif event == 'batch_started':
                self.pending.append(f"优化 · {update['label']}，本阶段计划 {update['batch_total']} 次")
            elif event == 'batch_completed':
                self.pending.append(f"批次完成 · {self._status()}")
            elif event == 'search_finished':
                self.pending.append('优化结束 · ' + REASONS.get(update['reason'], update['reason']))
            # Worker completions never write to the terminal; milestones on the
            # coordinator thread can be displayed immediately without per-row spam.
            if event in ('stage', 'stage_completed', 'message', 'batch_started', 'batch_completed', 'search_finished'):
                self._flush_pending()

    def _compact_status(self):
        state = self.snapshot
        if state.get('stage') != 'optimization' or 'completed' not in state:
            return self._status()
        best = state.get('best_W')
        best_text = '暂无' if best is None else f'{best:.2f}W'
        return (f"优化 {state['completed']}/{state['budget']}次预算"
                f" · 总{self.clock() - self.started:.0f}s"
                f" · 存{state.get('recorded', 0)}"
                f" · 达标{state.get('feasible', 0)}"
                f" / 未达标{state.get('infeasible', 0)}"
                f" / 不可用{state.get('unusable', 0)}"
                f" · 最低{best_text} · 推荐{state.get('recommended', 0)}")

    def _status(self):
        state = self.snapshot
        text = STAGES.get(state.get('stage'), '处理中')
        if state.get('stage') == 'optimization' and 'completed' in state:
            best = state.get('best_W')
            text = (state.get("label", "优化") + f" · 执行完成 {state['completed']}/{state['budget']} 次预算"
                    f" · 已保存 {state.get('recorded', 0)}"
                    f" · 达标 {state.get('feasible', 0)}"
                    f" / 未达标 {state.get('infeasible', 0)}"
                    f" / 不可用 {state.get('unusable', 0)}"
                    f" · 最低可行功耗 {best if best is not None else '尚未发现'} W"
                    f" · 推荐 {state.get('recommended', 0)}")
            if state.get('batch_total'):
                text += f" · 本阶段 {state.get('batch_completed', 0)}/{state['batch_total']}"
            if state['completed'] > state.get('recorded', 0):
                text += ' · 等待按计划保存回执'
            text += f' · 距上次保存 {self.clock() - self.last_receipt:.0f}s'
        return text + (f' · 阶段 {self.clock() - self.stage_started:.0f}s'
                       f' / 总用时 {self.clock() - self.started:.0f}s')

    def _line(self, text):
        self.stream.write('[进度] ' + text + '\n')
        self.stream.flush()

    def _clear(self):
        if self.terminal and self.width:
            self.stream.write('\r' + ' ' * self.width + '\r')
            self.width = 0

    def _flush_pending(self):
        if self.pending:
            self._clear()
            for text in self.pending:
                self._line(text)
            self.pending.clear()
            self.last_print = self.clock()

    def _tick(self):
        with self.lock:
            self._flush_pending()
            now = self.clock()
            if not self.terminal and now - self.last_print < self.plain_interval:
                return
            text = '[进度] ' + self._compact_status()
            if self.terminal:
                # Fixed-width ASCII padding handles Chinese wide characters too.
                import shutil
                import unicodedata
                limit = max(20, shutil.get_terminal_size((120, 24)).columns - 1)
                visible, width = '', 0
                for character in text:
                    size = 2 if unicodedata.east_asian_width(character) in ('W', 'F') else 1
                    if width + size > limit:
                        break
                    visible += character
                    width += size
                self.stream.write('\r' + visible + ' ' * max(0, self.width - width))
                self.width = width
                self.stream.flush()
            else:
                self._line(self._status())
            self.last_print = now

    def _loop(self):
        try:
            while not self.stop.wait(self.interval):
                self._tick()
        except OSError:
            # A disconnected output stream does not cancel an in-flight solver.
            self.stop.set()
