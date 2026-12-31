import asyncio
import sys

import pytest

from voice_agent.bridge import Bridge, UncertainOutcome


async def test_out_of_order_responses_drain_stderr_and_bound_notifications():
    # A protocol peer, not AdaptiveAgent. Floods beyond the consumer's queue capacity.
    source = r"""
import sys,json,time,threading
def send(value):
    print(json.dumps(value),flush=True)
def answer(r):
    if r['method']=='initialize':
        from voice_agent.bridge import REQUIRED
        value={'protocolVersion':'1.20','capabilities':{'methods':list(REQUIRED)}}
    elif r['method']=='slow':
        time.sleep(.4)
        value={'slow':True}
    elif r['method']=='flood':
        sys.stderr.write('x'*500000);sys.stderr.flush()
        for i in range(400):
            send({'jsonrpc':'2.0','method':'agent/event','params':{'seq':i}})
        value={'fast':True}
    else:
        time.sleep(10); return
    send({'jsonrpc':'2.0','id':r['id'],'result':value})
for line in sys.stdin:
    threading.Thread(target=answer,args=(json.loads(line),),daemon=True).start()
"""
    bridge = Bridge([sys.executable, "-c", source], ".")
    try:
        await bridge.start()
        slow = asyncio.create_task(bridge.call("slow"))
        fast = await bridge.call("flood", timeout=2)
        assert fast == {"fast": True}
        assert not slow.done()
        assert await slow == {"slow": True}
        assert bridge.notifications.qsize() == 256
        assert bridge.gap
        assert bridge.stderr
        with pytest.raises(UncertainOutcome, match="outcome"):
            await bridge.call("lost", timeout=0.01)
        pending = asyncio.create_task(bridge.call("lost"))
        await asyncio.sleep(0.01)
        bridge.process.kill()
        with pytest.raises(UncertainOutcome):
            await pending
        assert not bridge.pending
    finally:
        await bridge.close()
