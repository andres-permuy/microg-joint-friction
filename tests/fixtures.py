"""Deterministic bench fixtures; timing tests only."""
from acquisition.motor import ACTIVE, CPR, EXPECTED, IDLE, READS
from src.teensy_interface import SensorFrame

class FakeClock:
    def __init__(self): self.t=0.
    def __call__(self): return self.t
    def sleep(self,s): self.t+=max(0,s)

class FakeController:
    """Deterministic mock, not a motor model or hardware qualification."""
    def __init__(self,c,scenario):
        self.c=c; self.scenario=scenario; self.last=c(); self.cmd=0; self.pwm=0.; self.rpm=0.; self.pos=-12949.; self.writes=[]; self.did_drive=False
    def advance(self):
        self.c.sleep(.00035); now=self.c(); d=now-self.last; self.last=now
        self.pwm+=max(-6553.4*d,min(6553.4*d,self.cmd-self.pwm))
        if self.scenario=='stall': target=0
        else: target=max(0,(self.pwm-1100)/14)
        if self.scenario=='overspeed' and self.did_drive: self.rpm=200; target=200
        if self.scenario=='reverse' and self.did_drive: target=-60
        if self.pwm>1: self.rpm+=(target-self.rpm)*min(1,d/.08)
        else: self.rpm=max(0,self.rpm-55*d)
        self.pos+=self.rpm*CPR/60*d
    def DutyM1(self,a,d):
        self.advance(); self.writes.append(d)
        if d: self.did_drive=True
        if d and self.scenario=='ack_failure': return False
        if not d and self.scenario=='zero_failure': return False
        self.cmd=d; return True
    def __getattr__(self,name):
        if name not in EXPECTED and name not in READS: raise AttributeError(name)
        def read(a):
            self.advance()
            if name in EXPECTED:
                v=EXPECTED[name]
                if name=='GetTimeout' and self.scenario=='bad_config': v=(0.,)
                return (True,*v)
            if name=='ReadEncM1':
                if self.did_drive and self.scenario=='slow_read': self.c.sleep(.06)
                return (True,round(self.pos)%2**32,0)
            if name=='ReadSpeedM1': return (True,round(abs(self.rpm)*CPR/60),int(self.rpm<0))
            if name=='ReadPWMs': return (True,0 if self.scenario=='pwm_mismatch' else round(self.pwm),0)
            if name=='ReadCurrents': return (True,-90 if self.did_drive and self.scenario=='current' else (-45 if self.pwm>1 else 0),0)
            if name=='ReadMainBatteryVoltage': return (True,245 if self.did_drive and self.scenario=='voltage' else 242)
            if name=='ReadError':
                if self.did_drive and self.scenario in ('disconnect','zero_failure'): raise OSError('simulated disconnect')
                return (True,0x23070000 if self.did_drive and self.scenario=='status' else (ACTIVE if self.pwm>1 else IDLE))
        return read

class MemoryJournal:
    def __init__(self): self.events=[]
    def log(self,kind,**data): self.events.append((kind,data))

class FakeTeensy:
    def __init__(self, clock, controller, scenario='normal'):
        self.clock=clock; self.rc=controller; self.scenario=scenario; self.seq=0; self.calls=0
    def read_sample(self):
        self.calls+=1; start=round(self.clock()*1e9)
        active=self.rc.did_drive
        self.clock.sleep(.005 if not(active and self.scenario=='slow') else .060)
        end=round(self.clock()*1e9)
        if active and self.scenario=='disconnect': raise RuntimeError('mock sensor disconnected')
        self.seq=(self.seq+(2 if active and self.scenario=='gap' else 1))%2**32
        accel=(150,-158,-16440) if self.scenario!='wrong_angle' else (16400,0,0)
        return SensorFrame(self.seq,round(self.clock()*1e6)%2**32,not(active and self.scenario=='invalid_imu'),
                           (0,0,0),accel,(0 if active and self.scenario=='adc_rail' else 2048,-1,-1,-1,-1),start,end)
