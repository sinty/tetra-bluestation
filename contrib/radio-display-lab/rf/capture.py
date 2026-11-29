"""Receive-only RTL-SDR IQ recorder using continuously queued USB transfers.

Writes unsigned interleaved 8-bit IQ plus receiver metadata. Does not send any
radio or network data. A bounded writer queue aborts rather than silently losing
buffers in Python. Hardware/USB loss still requires checking BSCH continuity.
"""
import argparse
import ctypes as c
import ctypes.util
import json
import os
from pathlib import Path
import queue
import threading
import time

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('output',type=Path)
    p.add_argument('--seconds',type=float,default=8)
    p.add_argument('--center',type=int,default=439000000)
    p.add_argument('--rate',type=int,default=2048000)
    p.add_argument('--gain',type=int,default=197,help='Tuner gain in tenths of dB')
    p.add_argument('--library',help='Path to an installed librtlsdr/rtlsdr.dll')
    p.add_argument('--stop-file',type=Path,help='Finish gracefully when this local file appears')
    args=p.parse_args()
    maximum=600 if args.stop_file else 120
    if not 0<args.seconds<=maximum:p.error('--seconds exceeds the allowed capture duration')
    if args.stop_file and args.stop_file.exists():p.error('Stop file already exists')
    if args.output.exists() or Path(str(args.output)+'.json').exists():p.error('Output already exists')
    dll_dir=None
    library=args.library
    if library is None:
        library=r'D:\Radio\sdrpp\sdrpp_windows_x64\rtlsdr.dll' if os.name=='nt' else ctypes.util.find_library('rtlsdr')
    if not library:raise SystemExit('No installed librtlsdr found; pass --library')
    if os.name=='nt':dll_dir=os.add_dll_directory(str(Path(library).resolve().parent))
    d=c.CDLL(library)
    callback_type=c.CFUNCTYPE(None,c.POINTER(c.c_ubyte),c.c_uint32,c.c_void_p)
    d.rtlsdr_open.argtypes=[c.POINTER(c.c_void_p),c.c_uint]
    d.rtlsdr_close.argtypes=[c.c_void_p]
    d.rtlsdr_reset_buffer.argtypes=[c.c_void_p]
    d.rtlsdr_set_sample_rate.argtypes=[c.c_void_p,c.c_uint32]
    d.rtlsdr_set_center_freq.argtypes=[c.c_void_p,c.c_uint32]
    d.rtlsdr_set_tuner_gain_mode.argtypes=[c.c_void_p,c.c_int]
    d.rtlsdr_set_tuner_gain.argtypes=[c.c_void_p,c.c_int]
    d.rtlsdr_get_sample_rate.argtypes=[c.c_void_p];d.rtlsdr_get_sample_rate.restype=c.c_uint32
    d.rtlsdr_get_center_freq.argtypes=[c.c_void_p];d.rtlsdr_get_center_freq.restype=c.c_uint32
    d.rtlsdr_read_async.argtypes=[c.c_void_p,callback_type,c.c_void_p,c.c_uint32,c.c_uint32]
    d.rtlsdr_cancel_async.argtypes=[c.c_void_p]
    dev=c.c_void_p()
    if d.rtlsdr_open(c.byref(dev),0):raise SystemExit('Cannot open RTL-SDR receiver')
    meta={'center_hz':args.center,'sample_rate':args.rate,'seconds':args.seconds,'gain_tenth_db':args.gain,'library':library,'capture_mode':'rtlsdr_read_async','usb_buffers':32,'usb_buffer_bytes':262144,'setup':{},'python_queue_overflows':0}
    pending=queue.Queue(maxsize=64);errors=[];received=0;written=0;first_callback=None;calls=0
    target=round(args.seconds*args.rate)*2
    def writer():
        nonlocal written
        try:
            with args.output.open('xb') as out:
                while True:
                    data=pending.get()
                    if data is None:break
                    out.write(data);written+=len(data)
        except Exception as exc:
            errors.append('Writer: '+str(exc));d.rtlsdr_cancel_async(dev)
    @callback_type
    def callback(buf,length,ctx):
        nonlocal received,first_callback,calls
        if first_callback is None:first_callback=time.time()
        calls+=1
        n=min(int(length),target-received)
        try:
            if n:
                pending.put_nowait(c.string_at(buf,n));received+=n
            if received>=target:d.rtlsdr_cancel_async(dev)
        except queue.Full:
            meta['python_queue_overflows']+=1;errors.append('Writer queue overflow');d.rtlsdr_cancel_async(dev)
        except Exception as exc:
            errors.append('Callback: '+str(exc));d.rtlsdr_cancel_async(dev)
    thread=None;watchdog=None;stop_monitor=None;monitor_finished=threading.Event();stop_requested=False
    try:
        for name,value in [('rtlsdr_set_sample_rate',args.rate),('rtlsdr_set_center_freq',args.center),('rtlsdr_set_tuner_gain_mode',1),('rtlsdr_set_tuner_gain',args.gain)]:
            status=getattr(d,name)(dev,value);meta['setup'][name]=status
            if status:raise RuntimeError(name+' failed: '+str(status))
        meta['actual_sample_rate']=d.rtlsdr_get_sample_rate(dev)
        meta['actual_center_hz']=d.rtlsdr_get_center_freq(dev)
        if meta['actual_sample_rate']!=args.rate:raise RuntimeError('Actual sample rate differs from requested')
        if d.rtlsdr_reset_buffer(dev):raise RuntimeError('Cannot reset receive buffer')
        thread=threading.Thread(target=writer);thread.start()
        if args.stop_file:
            def monitor_stop():
                nonlocal stop_requested
                while not monitor_finished.wait(.1):
                    if args.stop_file.exists():
                        stop_requested=True;d.rtlsdr_cancel_async(dev);return
            stop_monitor=threading.Thread(target=monitor_stop);stop_monitor.start()
        def timeout():
            errors.append('Capture watchdog expired');d.rtlsdr_cancel_async(dev)
        watchdog=threading.Timer(args.seconds+12,timeout);watchdog.start()
        meta['started_unix']=time.time()
        print('Receiving only; '+str(args.seconds)+' seconds',flush=True)
        meta['read_async_result']=d.rtlsdr_read_async(dev,callback,None,32,262144)
    finally:
        monitor_finished.set()
        if stop_monitor:stop_monitor.join(timeout=1)
        if watchdog:watchdog.cancel()
        if thread:
            # The writer normally drains concurrently. Avoid blocking indefinitely
            # if it failed before consuming its queue.
            while thread.is_alive():
                try:pending.put(None,timeout=.1);break
                except queue.Full:continue
            thread.join(timeout=5)
            if thread.is_alive():errors.append('Writer did not finish')
        d.rtlsdr_close(dev)
        meta.update(bytes=written,received_bytes=received,callbacks=calls,first_callback_unix=first_callback,finished_unix=time.time(),errors=errors)
        meta.update(requested_seconds=args.seconds,seconds=written/(2*args.rate),stop_file_requested=stop_requested)
        complete=written==target or (stop_requested and written>0 and written==received)
        meta['valid_receiver_setup']=not errors and complete and meta.get('read_async_result')==0
        Path(str(args.output)+'.json').write_text(json.dumps(meta,indent=2),encoding='utf-8')
    print(json.dumps(meta,indent=2),flush=True)
    return 0 if meta['valid_receiver_setup'] else 1

if __name__=='__main__':raise SystemExit(main())
