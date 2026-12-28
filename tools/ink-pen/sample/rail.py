# An original rail scene, composed as brush movements only. No imported raster, SVG or imagegen.
# Regenerate via: python3 sample/rail.py
from pathlib import Path
import json, random, math
R=random.Random(724); C=[]; current=None
def c(op,**kw): C.append(dict(op=op,**kw))
def brush(col,sz,tool='marker'):
 global current
 v=(col,sz,tool)
 if v!=current:c('brush',color=col,size=sz,tool=tool);current=v
def pts(v):
 # Real tablets report intermediate points along a continuous drag, not only its two endpoints.
 q=[];prev=None
 for x,y,*pr in v:
  p=(x,y,(pr or [1])[0])
  if prev:
   n=max(1,math.ceil(math.dist(prev[:2],p[:2])/3))
   q.extend(tuple(a+(b-a)*j/n for a,b in zip(prev,p)) for j in range(1,n+1))
  else:q.append(p)
  prev=p
 v=q
 c('stroke',points=[[round(min(511,max(0,x)),2),round(min(319,max(0,y)),2),round((z or [1])[0],2)]for x,y,*z in v])
def line(col,sz,*v):brush(col,sz,'pen' if any(len(p)>2 for p in v) else 'marker');pts(v)
def band(col,sz,y,x1,x2):line(col,sz,(x1,y),(x2,y))
def dot(col,sz,x,y):line(col,sz,(x-.5,y),(x+.5,y))
def shape(col,poly,step):
 brush(col,step*1.25)
 for y in range(math.ceil(min(y for x,y in poly)),math.ceil(max(y for x,y in poly)),step):
  yy=y+.01
  xs=sorted(x0+(yy-y0)*(x1-x0)/(y1-y0) for (x0,y0),(x1,y1) in zip(poly,poly[1:]+poly[:1]) if min(y0,y1)<=yy<max(y0,y1))
  for x0,x1 in zip(xs[::2],xs[1::2]):
   if x1>x0:pts([(x0,y),(x1,y)])
def layer(n):c('layer',name=n)
def preview(n):c('preview',name=n+'.png')
c('new',width=512,height=320,background='#182B43')
layer('01 SKY')
# bands of teal twilight; leave room around the moon
for j,col in enumerate(['#1B304A','#223C54','#2B485D','#36566B','#406173','#526F7B','#637F88']):
 band(col,15,91+j*15,0,511)
for i in range(30):dot(R.choice(['#738B9E','#AABDBE']),R.choice([1.6,2.3]),R.randint(9,503),R.randint(6,86))
dot('#DACB9F',39,397,57);dot('#FFECB9',35,396,56)
for x,y,w in [(365,73,32),(393,75,44),(402,70,25),(74,80,35),(92,77,28),(80,84,62)]:band('#4B6071',2.1,y,x,x+w)
preview('01-sky')
layer('02 RIDGES')
shape('#A2B8B9',[(0,170),(48,143),(75,150),(114,118),(138,137),(156,111),(192,135),(238,119),(262,132),(291,116),(328,147),(354,127),(380,137),(423,111),(453,130),(484,114),(511,126),(511,208),(0,208)],5)
shape('#648494',[(0,175),(47,151),(78,161),(117,130),(126,145),(151,125),(161,132),(159,120),(194,150),(235,129),(245,145),(263,139),(292,125),(310,145),(327,153),(357,135),(381,149),(423,122),(438,139),(452,138),(482,122),(511,137),(511,208),(0,208)],5)
shape('#405F70',[(0,181),(56,159),(99,171),(140,160),(222,180),(276,161),(320,177),(386,157),(423,164),(466,151),(511,166),(511,208),(0,208)],6)
for x,y in [(47,144),(112,120),(155,115),(232,122),(292,121),(420,116),(483,117)]:
 line('#C1CDCA',2,(x-5,y+5,.3),(x,y,1),(x+7,y+5,.25))
for i in range(20):
 x=R.randint(6,490);band('#D3C194',1.6,R.randint(181,192),x,x+2.3)
layer('03 VIADUCT')
band('#243F4B',105,254,0,511);band('#1B313F',70,300,0,511)
for i in range(28):
 x=R.randrange(0,492);band(R.choice(['#344D58','#435F66']),R.choice([1.2,2.0]),R.randint(257,318),x,x+R.randint(5,25))
for x in (12,116,220,324,428):
 shape('#152936',[(x-3,235),(x+17,235),(x+11,298),(x,298)],6)
 line('#506774',2.3,(x,244),(x+1,296))
for y,sz,col in [(233,10,'#172A38'),(236,3,'#7D9397'),(245,5,'#142938'),(229,2.3,'#BBC1B9')]:band(col,sz,y,0,511)
for x in range(-12,520,24):line('#607A82',2,(x,238),(x+12,245),(x+24,238))
preview('02-viaduct')
layer('04 LAST TRAIN')
for a,b in [(78,229),(232,391)]:
 band('#172733',10,224,a+8,b-8)
 for x in (a+17,b-17):
  dot('#10222F',11,x,226);dot('#66747B',5,x,226);dot('#273640',2.2,x,226)
 for y,sz,col in [(198,13,'#2A3E4D'),(208,23,'#D1BE9A'),(216,10,'#AB5544'),(221,3.2,'#763F3C')]:band(col,sz,y,a+sz/2,b-sz/2)
 band('#F5DBA9',2,199,a+8,b-7)
 for x in range(a+8,b-13,15):
  band('#284050',9,205,x+1,x+9);band('#ECC382',6.8,205,x+2,x+8)
  band('#FFE1AA',1.2,203,x+1,x+8);line('#B98E5E',1.3,(x+7,203),(x+7,208))
 for x in (a+28,b-21):
  line('#6E716A',1.3,(x,201),(x,219));line('#DFD0B0',1,(x+1.5,201),(x+1.5,219))
 for x in (a+38,a+91):band('#405966',3.8,192,x,x+14);band('#92A1A3',1.3,191,x+1,x+13)
line('#556770',1.8,(160,194),(144,185),(158,178),(169,185),(157,193))
band('#6B8088',1.8,177,152,166)
line('#2A424E',1.7,(0,177),(147,176),(277,179),(393,176),(511,179))
line('#2E424F',3.6,(381,201),(386,202),(388,209))
dot('#FFDE8B',4.5,388,212);dot('#AF4D4B',2.6,82,213)
layer('05 SNOW')
for x,y in [(41,195),(451,198)]:
 line('#2A404D',3.5,(x,y-42),(x,228));line('#9CA7A2',1,(x-1,y-40),(x-1,226))
 line('#273D48',3.5,(x,y-37),(x+3,y-43),(x+13,y-43));band('#F5CA84',2.7,y-42,x+9,x+14)
for x,base,h in [(6,319,67),(25,323,49),(483,325,54),(503,325,75)]:
 line('#122A34',3,(x,base-h),(x,base))
 for j in range(1,9):
  yy=base-h+h*j/10;ww=h*(.045+.015*j)
  line('#122A34',4,(x-ww,yy+3,.21),(x,yy-4,1),(x+ww,yy+4,.18))
for i in range(22):
 x=R.randint(5,504);y=R.randint(83,315)
 if not(73<x<397 and 190<y<226):dot('#9EB2B8',R.choice([1.2,1.9]),x,y)
preview('03-night-train');c('save',name='night-train.ink');c('status')
Path(__file__).with_name('night-train.jsonl').write_text(''.join(json.dumps(v,separators=(',',':'))+'\n' for v in C))
print(sum(x['op']=='stroke' for x in C),'strokes;',len(C),'commands')
