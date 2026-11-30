"""Continue authorized text research in owned background tabs.

Uses the existing typed fork grant, account lock and single-use creation journal.
It never adopts/focuses the user's foreground tab or clears access restrictions.
"""
import argparse
import json
from pathlib import Path
import xhs_bridge as bridge


def prepare(project,parent,binding,intent,authorization):
    # Existing forks validate every parent proof and STOP before creation.
    # A failed/unknown initialization cannot be replayed by this wrapper.
    result=bridge.fork_binding(project,parent,binding,intent,authorization)
    mode=bridge.text_mode(project,binding,'background')
    return {'binding':binding,'preparation':result,'text_mode':mode,
            'window_focus_requested':False,'parent_tab_operated':False,
            'body_validation_still_required':result.get('body_validation_still_required',False),
            'scope':'rendered_public_web_only'}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--project',type=Path,required=True);p.add_argument('--parent',required=True)
    p.add_argument('--binding',required=True);p.add_argument('--intent',required=True)
    p.add_argument('--authorization',required=True)
    a=p.parse_args();print(json.dumps(prepare(a.project,a.parent,a.binding,a.intent,a.authorization),ensure_ascii=False))

if __name__=='__main__':main()
