"""Draws the three board PDFs in the current folder. Needs: pip install opencv-python-headless reportlab"""
import cv2,numpy as np
from reportlab.pdfgen import canvas
from reportlab.lib.units import mm
from reportlab.lib.colors import HexColor,black
W,H,S=420,297,34; x0,y0=(W-8*S)/2,(H-8*S)/2; M=30
D=cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
def make(out,dark,light):
    c=canvas.Canvas(out,pagesize=(W*mm,H*mm)); c.setTitle('Chess board for the camera, A3, 34 mm squares')
    for r in range(8):
        for f in range(8):
            c.setFillColor(HexColor(dark if (r+f)%2==0 else light)); c.rect((x0+f*S)*mm,(y0+r*S)*mm,S*mm,S*mm,stroke=0,fill=1)
    gap=14
    pos={0:(x0-gap-M,y0+8*S-M),1:(x0+8*S+gap,y0+8*S-M),2:(x0+8*S+gap,y0),3:(x0-gap-M,y0)}
    for i,(x,y) in pos.items():
        g=cv2.aruco.generateImageMarker(D,i,6); u=M/6; c.setFillColor(black); c.rect(x*mm,y*mm,M*mm,M*mm,stroke=0,fill=1); c.setFillColor(HexColor('#ffffff'))
        for a in range(6):
            for b in range(6):
                if g[a,b]: c.rect((x+b*u)*mm,(y+(5-a)*u)*mm,(u+.05)*mm,(u+.05)*mm,stroke=0,fill=1)
    c.setFont('Helvetica',10); c.setFillColor(HexColor('#333333'))
    for i in range(8):
        c.drawCentredString((x0-5)*mm,(y0+i*S+S/2-1.5)*mm,str(i+1)); c.drawCentredString((x0+i*S+S/2)*mm,(y0-5)*mm,'abcdefgh'[i])
    c.setStrokeColor(black); X=x0+8*S+gap; Y=H/2; c.line(X*mm,Y*mm,(X+50)*mm,Y*mm)
    for e in(0,50): c.line((X+e)*mm,(Y-2)*mm,(X+e)*mm,(Y+2)*mm)
    c.setFont('Helvetica',8); c.drawString(X*mm,(Y+4)*mm,'This line must measure 50 mm'); c.drawString(X*mm,(Y-7)*mm,'Print on A3 at 100%, matte paper')
    c.save()

SETS={'sage':('#65776a','#a1ae9d'),'slate':('#5c6c7d','#9ba8b3'),'clay':('#8f7061','#bfa797')}
if __name__=='__main__':
    for n,(d,l) in SETS.items(): make(f'board-a3-{n}.pdf',d,l)
