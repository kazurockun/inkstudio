# Test tools/call over the actual stdio MCP pipe; verify the image content equals its native PNG.
from pathlib import Path
import subprocess,sys,base64,json
if len(sys.argv)!=4:raise SystemExit("python3 test_mcp.py BINARY WRAPPER EMPTY_OUTPUT_DIR")
exe,wrap,out=sys.argv[1:]
p=subprocess.Popen([sys.executable,wrap,exe,out],stdin=subprocess.PIPE,stdout=subprocess.PIPE,encoding='utf-8')
i=0
def call(m,params):
 global i;i+=1
 p.stdin.write(json.dumps({'jsonrpc':'2.0','id':i,'method':m,'params':params})+'\n');p.stdin.flush()
 o=json.loads(p.stdout.readline());assert o['id']==i and not o.get('error'),o
 return o['result']
assert call('initialize',{'protocolVersion':'2025-06-18','capabilities':{},'clientInfo':{'name':'qa','version':'1'}})['protocolVersion']=='2025-06-18'
p.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n');p.stdin.flush()
assert len(call('tools/list',{})['tools'])==9
def tool(t,**a):
 o=call('tools/call',{'name':'ink_'+t,'arguments':a});assert not o['isError'],o;return o['content']
tool('new',width=192,height=128)
tool('brush',color='#D04239',size=18,tool='pen')
tool('stroke',points=[[10,25,.15],[52,32,.45],[133,72,1],[175,94,.8]])
im=tool('preview',name='rpc.png')[1];assert im['mimeType']=='image/png'
assert base64.b64decode(im['data'])==(Path(out)/'rpc.png').read_bytes()
res=tool('save',name='rpc.ink');assert (Path(out)/'rpc.ink').read_bytes()[:2]==b'PK'
print('MCP stdio initialize, tool list (9), brush, commit, inline native PNG, layered .ink: PASS')
p.stdin.close();assert p.wait(timeout=8)==0
