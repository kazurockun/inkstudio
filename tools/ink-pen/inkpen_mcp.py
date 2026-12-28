#!/usr/bin/env python3
"""InkStudio local stdio MCP server. No network or external Python packages."""
import base64, json, os, subprocess, sys, uuid
from pathlib import Path
def obj(**props):
    return {"type":"object","properties":props,"additionalProperties":False}
num={"type":"number"}; str_={"type":"string"}
def sch(desc,props,required=()):
    return {"description":desc,"inputSchema":dict(obj(**props),required=list(required))}
tools={
    'ink_new':sch('Create ONE blank InkStudio CPU canvas per session; dimensions in pixels.',{'width':{'type':'integer','minimum':16,'maximum':2048},'height':{'type':'integer','minimum':16,'maximum':2048},'background':str_},['width','height']),
    'ink_brush':sch('Select a brush; #RRGGBB, width in pixels, tool=pen/soft/eraser/marker.',dict(color=str_,size=num,tool={'enum':['pen','soft','eraser','marker'],'type':'string'},opacity=num),['color','size']),
    'ink_stroke':sch('Draw one freehand line (or one point) using [x,y,pressure] samples; pressure is 0..1 and positions in document pixels.',dict(points={'type':'array','minItems':1,'maxItems':2048,'items':{'type':'array','minItems':3,'maxItems':3,'items':num}}),['points']),
    'ink_layer':sch('Create or select a named paint layer. New layers go on top.',{'name':str_},['name']),
    'ink_undo':sch('Reverse the most recent native drawing/layer edit.',{}),
    'ink_status':sch('List native canvas dimensions, layers and commit counter.',{}),
    'ink_preview':sch('Save a PNG and return the actual canvas as an image for visual feedback. No image generation.',{'name':str_}),
    'ink_save':sch('Save the layered document in the native .ink format.',{'name':str_})
}
def rpc(id,result=None,error=None):
    msg={'jsonrpc':'2.0','id':id,('error' if error is not None else 'result'):(error if error is not None else result)}
    print(json.dumps(msg,ensure_ascii=False,separators=(',',':')),flush=True)
def main():
    if len(sys.argv)!=3:
        sys.exit('Usage: python3 inkpen_mcp.py ABSOLUTE_INK_PEN_BINARY PRIVATE_OUTPUT_DIRECTORY')
    exe,root=Path(sys.argv[1]).resolve(strict=True),Path(sys.argv[2]).resolve()
    root.mkdir(parents=True,exist_ok=True)
    proc=subprocess.Popen([str(exe),str(root)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,encoding='utf8',bufsize=1)
    try:
        while True:
            line=sys.stdin.buffer.readline(512*1024+1)
            if not line:break
            if len(line)>512*1024:break
            try:m=json.loads(line)
            except (ValueError,UnicodeError):rpc(None,error={'code':-32700,'message':'parse error'});continue
            if not isinstance(m,dict):rpc(None,error={'code':-32600,'message':'invalid request'});continue
            method=m.get('method');id=m.get('id')
            if 'id' not in m:continue
            if method=='initialize':
                v=m.get('params',{}).get('protocolVersion');supported=('2025-11-25','2025-06-18','2025-03-26','2024-11-05')
                rpc(id,{'protocolVersion':v if v in supported else supported[0],'capabilities':{'tools':{}},'serverInfo':{'name':'ink-pen','version':'0.1.0'}});continue
            if method=='ping':rpc(id,{});continue
            if method=='tools/list':rpc(id,{'tools':[dict(name=k,**t) for k,t in tools.items()]});continue
            if method!='tools/call':rpc(id,error={'code':-32601,'message':'method not found'});continue
            try:
                args=m['params'];name=args['name']
                if name not in tools:raise ValueError('tool not found')
                inp=args.get('arguments',{});op=name[4:]
                if not isinstance(inp,dict) or 'op' in inp:raise ValueError('expected object of tool parameters')
                cmd={**inp,'op':op}
                if op in ('preview','save') and 'name' not in cmd:cmd['name']=op+'-'+uuid.uuid4().hex+('.png' if op=='preview' else '.ink')
                proc.stdin.write(json.dumps(cmd)+'\n');proc.stdin.flush()
                s=proc.stdout.readline()
                if not s:raise RuntimeError('engine exited, restart MCP server')
                answer=json.loads(s)
                if not answer['ok']:raise ValueError(answer.get('error','engine command failed'))
                content=[{'type':'text','text':json.dumps(answer['result'],ensure_ascii=False)}]
                if op=='preview':
                    # Only read after the native bridge created and validated this unique file.
                    image=root/answer['result']['name']
                    content.append({'type':'image','mimeType':'image/png','data':base64.b64encode(image.read_bytes()).decode('ascii')})
                rpc(id,{'content':content,'isError':False})
            except (OSError,RuntimeError,ValueError,TypeError,KeyError) as e:rpc(id,{'content':[{'type':'text','text':str(e)}],'isError':True})
    finally:
        proc.stdin.close()
        try:proc.wait(timeout=6)
        except subprocess.TimeoutExpired:proc.terminate();proc.wait(timeout=3)
if __name__=='__main__':main()
