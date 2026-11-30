"""Contain only subprocesses launched by Neptune, including their descendants.

Windows children start suspended, enter a private kill-on-close Job Object, then
resume. No PID scans or process-name kills are used for termination. Native
workers keep their existing execution and resource limits.
"""
from __future__ import annotations
import contextlib
import contextvars
import os
import signal
import subprocess
import threading
import time

_scope = contextvars.ContextVar('neptune_owned_process_scope', default=None)
_unreaped = set()

class ProcessCleanupError(RuntimeError):
    """Owned handles remain retained; capacity must remain recovery-required."""
    def __init__(self,processes,cause):
        self.processes=processes
        super().__init__('Owned process cleanup not acknowledged: '+str(cause))

if os.name == 'nt':
    import ctypes
    from ctypes import wintypes
    _kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    _size = ctypes.c_size_t
    class _BasicLimits(ctypes.Structure):
        _fields_ = [('user',ctypes.c_longlong),('job',ctypes.c_longlong),('flags',wintypes.DWORD),
                    ('minimum',_size),('maximum',_size),('processes',wintypes.DWORD),
                    ('affinity',_size),('priority',wintypes.DWORD),('scheduling',wintypes.DWORD)]
    class _Counters(ctypes.Structure):
        _fields_ = [(name,ctypes.c_ulonglong) for name in ('read','write','other','read_bytes','write_bytes','other_bytes')]
    class _Limits(ctypes.Structure):
        _fields_ = [('basic',_BasicLimits),('io',_Counters),('process_memory',_size),('job_memory',_size),
                    ('peak_process',_size),('peak_job',_size)]
    class _Accounting(ctypes.Structure):
        _fields_ = [(name,ctypes.c_longlong) for name in ('user','kernel','period_user','period_kernel')] + [
            ('faults',wintypes.DWORD),('total',wintypes.DWORD),('active',wintypes.DWORD),('terminated',wintypes.DWORD)]
    class _Thread(ctypes.Structure):
        _fields_ = [('size',wintypes.DWORD),('usage',wintypes.DWORD),('tid',wintypes.DWORD),
                    ('pid',wintypes.DWORD),('priority',wintypes.LONG),('delta',wintypes.LONG),('flags',wintypes.DWORD)]
    for name,args,result in (
        ('CreateJobObjectW',[ctypes.c_void_p,wintypes.LPCWSTR],wintypes.HANDLE),
        ('SetInformationJobObject',[wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD],wintypes.BOOL),
        ('AssignProcessToJobObject',[wintypes.HANDLE,wintypes.HANDLE],wintypes.BOOL),
        ('QueryInformationJobObject',[wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD,ctypes.c_void_p],wintypes.BOOL),
        ('TerminateJobObject',[wintypes.HANDLE,wintypes.UINT],wintypes.BOOL),
        ('CloseHandle',[wintypes.HANDLE],wintypes.BOOL),
        ('CreateToolhelp32Snapshot',[wintypes.DWORD,wintypes.DWORD],wintypes.HANDLE),
        ('Thread32First',[wintypes.HANDLE,ctypes.POINTER(_Thread)],wintypes.BOOL),
        ('Thread32Next',[wintypes.HANDLE,ctypes.POINTER(_Thread)],wintypes.BOOL),
        ('OpenThread',[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD],wintypes.HANDLE),
        ('ResumeThread',[wintypes.HANDLE],wintypes.DWORD)):
        function=getattr(_kernel,name);function.argtypes=args;function.restype=result
    def _checked(ok):
        if not ok:raise ctypes.WinError(ctypes.get_last_error())
    def _resume_initial_thread(pid):
        snapshot=_kernel.CreateToolhelp32Snapshot(4,0)
        if snapshot == ctypes.c_void_p(-1).value:raise ctypes.WinError(ctypes.get_last_error())
        try:
            row=_Thread();row.size=ctypes.sizeof(row);threads=[]
            present=_kernel.Thread32First(snapshot,ctypes.byref(row))
            while present:
                if row.pid==pid:threads.append(row.tid)
                present=_kernel.Thread32Next(snapshot,ctypes.byref(row))
            if len(threads)!=1:raise RuntimeError('Suspended owned child has no unique initial thread')
            thread=_kernel.OpenThread(2,False,threads[0]);_checked(thread)
            try:
                if _kernel.ResumeThread(thread)==0xffffffff:raise ctypes.WinError(ctypes.get_last_error())
            finally:_kernel.CloseHandle(thread)
        finally:_kernel.CloseHandle(snapshot)


class OwnedPopen(subprocess.Popen):
    def __init__(self,args,ownership_scope=True,**kwargs):
        self._job_handle=None
        self._tree_closed=False
        if os.name=='nt':
            handle=_kernel.CreateJobObjectW(None,None);_checked(handle)
            self._job_handle=handle
            limits=_Limits();limits.basic.flags=0x2000  # KILL_ON_JOB_CLOSE; no breakaway.
            try:_checked(_kernel.SetInformationJobObject(handle,9,ctypes.byref(limits),ctypes.sizeof(limits)))
            except BaseException:
                _kernel.CloseHandle(handle);self._job_handle=None;raise
            kwargs['creationflags']=kwargs.get('creationflags',0)|4|subprocess.CREATE_NO_WINDOW
        else:
            kwargs['start_new_session']=True
        try:
            super().__init__(args,**kwargs)
            if os.name=='nt':
                _checked(_kernel.AssignProcessToJobObject(self._job_handle,int(self._handle)))
                _resume_initial_thread(self.pid)
        except BaseException:
            if getattr(self,'_child_created',False):
                subprocess.Popen.terminate(self)
                subprocess.Popen.wait(self,timeout=5)
            if self._job_handle:_kernel.CloseHandle(self._job_handle);self._job_handle=None
            raise
        current=_scope.get()
        if ownership_scope and current is not None:current.append(self)

    def active_processes(self):
        if os.name=='nt' and self._job_handle:
            record=_Accounting()
            _checked(_kernel.QueryInformationJobObject(self._job_handle,1,ctypes.byref(record),ctypes.sizeof(record),None))
            return int(record.active)
        if self._tree_closed:return 0
        return int(self.poll() is None)

    def process_ids(self):
        """Diagnostic membership of this private Job Object; never kill by PID."""
        if os.name!='nt' or not self._job_handle:return [self.pid] if self.poll() is None else []
        capacity=16
        while capacity<=65536:
            buffer=ctypes.create_string_buffer(8+ctypes.sizeof(_size)*capacity)
            ok=_kernel.QueryInformationJobObject(self._job_handle,3,buffer,len(buffer),None)
            if ok:
                count=wintypes.DWORD.from_buffer(buffer,4).value
                return list((_size*count).from_buffer(buffer,8))
            if ctypes.get_last_error()!=234:raise ctypes.WinError(ctypes.get_last_error())
            capacity*=2
        raise RuntimeError('Owned process membership exceeds diagnostic bound')

    def terminate(self):
        if self._tree_closed:return
        if os.name=='nt' and self._job_handle:
            _checked(_kernel.TerminateJobObject(self._job_handle,1))
        elif os.name!='nt':
            try:os.killpg(self.pid,signal.SIGTERM)
            except ProcessLookupError:pass
        elif self.poll() is None:super().terminate()

    kill=terminate

    def wait_tree(self,timeout=5):
        start=time.monotonic();code=self.wait(timeout=timeout)
        while self.active_processes():
            if time.monotonic()-start>=timeout:raise subprocess.TimeoutExpired(self.args,timeout)
            time.sleep(.02)
        return code

    def close(self,timeout=5):
        if self._tree_closed:return
        # A successful parent may still have children. Reap that exact private
        # tree before acknowledging release of its operation's capacity.
        try:self.terminate();self.wait_tree(timeout)
        except BaseException as exc:
            _unreaped.add(self)
            raise ProcessCleanupError([self],exc) from exc
        if self._job_handle:
            _kernel.CloseHandle(self._job_handle);self._job_handle=None
        self._tree_closed=True
        _unreaped.discard(self)

    def __exit__(self,*args):
        try:return super().__exit__(*args)
        finally:self.close()


def popen(args,**kwargs):
    return OwnedPopen(args,**kwargs)


def terminate_tree(process,timeout=5):
    """Stop and acknowledge an already-owned handle, never a caller-supplied PID."""
    process.terminate()
    if isinstance(process,OwnedPopen):process.close(timeout)
    else:process.wait(timeout=timeout)  # Small injected test workers retain this contract.


def run(args,*,input=None,capture_output=False,timeout=None,check=False,**kwargs):
    if input is not None:
        if kwargs.get('stdin') is not None:raise ValueError('stdin and input arguments may not both be used')
        kwargs['stdin']=subprocess.PIPE
    if capture_output:
        if kwargs.get('stdout') is not None or kwargs.get('stderr') is not None:raise ValueError('stdout and stderr arguments may not be used with capture_output')
        kwargs.update(stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    process=popen(args,**kwargs)
    try:
        stdout,stderr=process.communicate(input,timeout=timeout)
        code=process.poll()
        if check and code:raise subprocess.CalledProcessError(code,args,output=stdout,stderr=stderr)
        return subprocess.CompletedProcess(args,code,stdout,stderr)
    finally:process.close()


@contextlib.contextmanager
def process_scope(cancel_check=None):
    """Thread-local operation ownership; all its subprocess trees are reaped."""
    children=[];token=_scope.set(children);stopped=threading.Event();watcher=None
    if cancel_check is not None:
        def watch():
            while not stopped.wait(.05):
                try:cancelled=cancel_check()
                except Exception:cancelled=True
                if cancelled:
                    for process in tuple(children):
                        try:process.terminate()
                        except Exception:pass
        watcher=threading.Thread(target=watch,name='neptune-owned-cancel',daemon=True);watcher.start()
    try:yield children
    finally:
        stopped.set()
        if watcher is not None:watcher.join(timeout=1)
        _scope.reset(token)
        failure=None;unresolved=[]
        for process in reversed(children):
            try:process.close()
            except BaseException as exc:failure=exc;unresolved.append(process);_unreaped.add(process)
        if failure is not None:raise ProcessCleanupError(unresolved,failure) from failure
