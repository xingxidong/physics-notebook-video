"""Render course stroke paths with Manim VMobjects, plus optional project-native scenes."""
import argparse,importlib.util,json,math,shutil,sys
from pathlib import Path
import numpy as np
from manim import Scene,MovingCameraScene,ImageMobject,VMobject,VGroup,Dot,tempconfig
from manim.constants import CapStyleType,LineJointType
from course import portion
from layout import focus_state
from board_flow import stroke_at, visible

def render(payload,output):
    data=json.loads(Path(payload).read_text());page=data['page'];native=data.get('native_scene')
    settings={'pixel_width':data['width'],'pixel_height':data['height'],'frame_rate':data['fps'],'media_dir':str(Path(payload).parent/'manim-media'),'output_file':'page','format':'mp4','disable_caching':True,'write_to_movie':True,'save_last_frame':False,'preview':False,'progress_bar':'none','verbosity':'WARNING'}
    if native:
        sys.path.insert(0,str(Path(native['source']).parent))
        spec=importlib.util.spec_from_file_location('physics_native_scene',native['source']);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        SceneClass=getattr(module,native.get('class','PhysicsScene'))
        if native.get('geometry_only'):
            from manim import MarkupText, Text, MathTex, Tex, Write

            class GeometryScene(SceneClass):
                def add(self,*objects):
                    for mob in objects:
                        if any(isinstance(child,(Text,MarkupText,MathTex,Tex)) for child in mob.get_family()):
                            raise ValueError('原生模型层的文字和公式请登记为共用板书动作。')
                    return super().add(*objects)

                def play(self,*animations,**kwargs):
                    pending=list(animations)
                    while pending:
                        animation=pending.pop()
                        if isinstance(animation,Write):
                            raise ValueError('原生模型层的落笔须使用共用板书时间轴。')
                        pending.extend(getattr(animation,'animations',[]))
                    return super().play(*animations,**kwargs)

            SceneClass=GeometryScene
    else:
        settings.update(frame_width=1280,frame_height=720)
        class NotebookScene(MovingCameraScene):
            def construct(self):
                self.add(ImageMobject(data['background']).set(width=1280,height=720))
                multiplier=self.camera.cairo_line_width_multiple
                def points(path):return np.array([[x-640,360-y,0] for x,y in path])
                def geometry(mob,path,e,opacity=1):
                    coords=points(path)
                    # Cairo can discard subpixel segments even with round caps.
                    # An actual filled disk preserves dot accents and point markers.
                    if max(np.linalg.norm(p-coords[0]) for p in coords)<.5:
                        center=coords.mean(axis=0);radius=e['width']/2
                        circle=np.array([center+radius*np.array([math.cos(a),math.sin(a),0]) for a in np.linspace(0,2*math.pi,25)])
                        mob.set_points_as_corners(circle);mob.close_path();mob.set_fill(e['color'],opacity=opacity);mob.set_stroke(opacity=0)
                    else:
                        mob.set_points_as_corners(coords);mob.set_fill(opacity=0);mob.set_stroke(color=e['color'],width=e['width']/multiplier,opacity=opacity)
                    return mob
                def make(e):return geometry(VMobject(cap_style=CapStyleType.ROUND,joint_type=LineJointType.ROUND),e['points'],e)
                dynamic=data.get('dynamic_frames',[]);max_count=max((len(f) for f in dynamic),default=0)
                dynamic_nodes=VGroup(*[make(next(f[i] for f in dynamic if i<len(f))) for i in range(max_count)])
                events=page['strokes'];nodes=VGroup(*[make(e).set_stroke(opacity=0) for e in events]);states=[None]*len(events)
                cursor=Dot(radius=5,color='#355c49').set_stroke('#fffef9',width=2/multiplier).set_opacity(0)
                layer=VGroup(dynamic_nodes,nodes,cursor);self.add(layer)
                def update(group,dt=0):
                    t=self.time
                    focus=focus_state(page,t);zoom=focus['zoom'];cx,cy=focus['center'];point=np.array([cx-640,360-cy,0])
                    self.camera.frame.set(width=1280/zoom).move_to(point*(1-1/zoom))
                    if dynamic:
                        frame=dynamic[min(len(dynamic)-1,int((t+1e-8)*data['fps']))]
                        for i,mob in enumerate(dynamic_nodes):
                            if i<len(frame):
                                e=frame[i];geometry(mob,e['points'],e)
                            else:mob.set_opacity(0)
                    cursor.set_opacity(0)
                    for i,(mob,event) in enumerate(zip(nodes,events)):
                        e=stroke_at(page,event,t)
                        f=max(0,min(1,(t-e['start'])/(e['end']-e['start'])))
                        state=0 if t<e['start'] or not visible(e,t) else 2 if f>=1 else 1
                        if state!=states[i] or state==1 or state==2 and e.get('follow'):
                            pts=portion(e['points'],f) if state==1 else e['points']
                            if len(pts)<2:pts=[pts[0],[pts[0][0]+.001,pts[0][1]]]
                            geometry(mob,pts,e,opacity=0 if state==0 else 1);states[i]=state
                            if state==1:cursor.move_to(points([pts[-1]])[0]).set_opacity(1)
                # Manim samples both ends of the interval; a half-frame offset
                # produces the exact shared-timeline frame count.
                layer.add_updater(update);update(layer);self.wait((page['frames']-.5)/data['fps'],frozen_frame=False)
        SceneClass=NotebookScene
    with tempconfig(settings):
        SceneClass.course_payload=data
        scene=SceneClass();scene.render();movie=Path(scene.renderer.file_writer.movie_file_path)
        shutil.copy2(movie,output)
    print(json.dumps({'renderer':'manim','frames':page['frames'],'native_scene':bool(native)}))

if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--input',required=True);ap.add_argument('--output',required=True);a=ap.parse_args();render(a.input,a.output)
