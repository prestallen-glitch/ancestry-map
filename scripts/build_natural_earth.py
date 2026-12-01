#!/usr/bin/env python3
"""Build data/natural_earth_land.geojson from Natural Earth 1:50m public-domain layers.

Download these into the current directory first (public domain, see data/NATURAL_EARTH_LICENSE.txt):
  B=https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson
  for f in ne_50m_land ne_50m_lakes ne_50m_admin_0_boundary_lines_land ne_50m_admin_1_states_provinces_lines; do
    curl -sfLO $B/$f.geojson; done
  python3 scripts/build_natural_earth.py data/natural_earth_land.geojson
"""
import json, sys
def rdp(pts, eps):
    if len(pts) < 3: return pts
    keep=[False]*len(pts); keep[0]=keep[-1]=True; stack=[(0,len(pts)-1)]
    while stack:
        a,b=stack.pop(); ax,ay=pts[a]; bx,by=pts[b]; dx,dy=bx-ax,by-ay; L=(dx*dx+dy*dy) or 1e-12
        best,bi=-1,-1
        for i in range(a+1,b):
            px,py=pts[i]; t=((px-ax)*dx+(py-ay)*dy)/L; t=max(0,min(1,t))
            d=(ax+t*dx-px)**2+(ay+t*dy-py)**2
            if d>best: best,bi=d,i
        if bi>=0 and best>eps*eps: keep[bi]=True; stack+=[(a,bi),(bi,b)]
    return [p for p,k in zip(pts,keep) if k]
def line(c,eps,ring=False):
    c=rdp([[round(x,2),round(y,2)] for x,y in c],eps)
    if ring and len(c)<4: return None
    return c
def geom(g,eps):
    t,c=g['type'],g['coordinates']
    if t=='Polygon': polys=[c]
    elif t=='MultiPolygon': polys=c
    elif t=='LineString': return {'type':'MultiLineString','coordinates':[line(c,eps)]}
    elif t=='MultiLineString': return {'type':'MultiLineString','coordinates':[x for x in (line(l,eps) for l in c) if len(x)>1]}
    out=[]
    for p in polys:
        rings=[r for r in (line(r,eps,True) for r in p) if r]
        if rings and rings[0]: out.append(rings)
    return {'type':'MultiPolygon','coordinates':out} if out else None
feats=[]
for fn,layer,eps,flt in [('ne_50m_land','land',0.03,None),('ne_50m_lakes','lake',0.03,lambda p:(p.get('scalerank') or 0)<=3),
                         ('ne_50m_admin_0_boundary_lines_land','border',0.04,None),('ne_50m_admin_1_states_provinces_lines','state',0.04,None)]:
    for f in json.load(open(fn+'.geojson'))['features']:
        if not f['geometry'] or (flt and not flt(f['properties'])): continue
        g=geom(f['geometry'],eps)
        if g and g['coordinates']: feats.append({'type':'Feature','properties':{'layer':layer},'geometry':g})
s=json.dumps({'type':'FeatureCollection','name':'natural_earth_poster_basemap',
  'source':'Natural Earth 1:50m (public domain): land, lakes (scalerank<=3), admin-0 boundary lines, admin-1 lines; coordinates rounded to 0.01 deg and simplified',
  'features':feats},separators=(',',':'))
open(sys.argv[1],'w').write(s); print(len(feats),len(s))
