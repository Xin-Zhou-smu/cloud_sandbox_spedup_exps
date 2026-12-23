"""Summarize locally archived TokenHub attempts without making API calls."""
from pathlib import Path
import argparse
import hashlib
import json
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from experiment_results import ROOT, read, atomic, grading_error, reason, campaign_jobs

def limits_label(runs):
    limits={(m.get('attempt_timeout_seconds'),m.get('agent_timeout_seconds'),m.get('grading_timeout_seconds'))
            for _,m,_ in runs}
    if len(limits)!=1:
        return '限时见各次尝试记录'
    total,agent,grading=limits.pop()
    if not total:
        return '限时见各次尝试记录'
    if not agent or not grading:
        return f'每次限时 {total} 秒'
    return f'解题 {agent} 秒 · 评分 {grading} 秒 · 总限时 {total} 秒'

def report(platform=None):
    matrix=read(Path(__file__).resolve().parents[1]/'experiment_matrix.json')
    marker=ROOT/(f'tokenhub-current-{platform}' if platform else 'tokenhub-current')
    if platform and not marker.is_file():
        raise ValueError('No campaign for this pool')
    current=marker.read_text().strip() if marker.exists() else None
    destination=ROOT/'tokenhub.md'
    if current:
        folder=ROOT/'series'/current
        matrix=read(folder/'updated-matrix.json') or read(folder/'matrix.json') or matrix
        if 'selected_model' in matrix:
            model=matrix['selected_model']
            matrix['models']={model:matrix['models'][model]}
        if 'selected_agent' in matrix or 'selected_model' in matrix or matrix.get('harbor_scope'):
            destination=ROOT/f'tokenhub-{current}.md'
    entries=sorted(ROOT.glob('*/tokenhub-compat/*/*/*/*/*/*/metadata.json'),key=lambda p:p.parent.name)
    dataset=matrix.get('dataset','SWERPG-Bench v1.3')
    tasks=matrix.get('pool_tasks')
    title=f'{matrix["pool_platform"]} · {len(tasks)} 题'  if tasks else matrix['instance_id']
    rows=['# TokenHub 单题兼容性验证','',title+' · '+dataset+' · 4 vCPU / 8 GiB / 10 GiB','',
          '每个组合只列最近一次尝试，全部尝试的链接见下表。F2P、P2P 按通过 / 失败 / 未执行排列。耗时为秒，阶段列括号内为占比。费用按实例生命周期估算，不含模型和快照存储。Token 数量为接口返回的输入和输出累计值，含探测，缓存计数方式因模型而异。','',
          '| Agent | 模型 | 平台 | 状态 | F2P | P2P | 准备 | 解题 | 评分及清理 | 总耗时 | 输入 / 输出 Token | 实例 USD |',
          '|---|---|---|---|---|---|---|---|---|---|---|---|']
    charges=read(ROOT/'tokenhub-daytona-usage.json')
    if charges:
        rows[4]+=' Daytona 如有完整用量记录，使用[平台费用](tokenhub-daytona-usage.json)替代估算。'
    if matrix.get('harbor'):
        rows[0]='# Harbor 断网解题与独立评分'
        rows[4]+=' 每次启动 Agent 前检查本地代理、公网和 DNS。解题实例删除后，在新实例核对基线并运行官方测试。'
    runs=[]
    for p in entries:
        m=read(p)
        if m.get('provider')!='TokenHub' or m.get('series')!=current:continue
        day=charges.get(m['run_id'],{})
        if day and set(day)==set(m.get('instance_ids',{})):
            m['sandbox_cost_usd']=round(sum(row['price'] for group in day.values() for row in group),7)
        d=p.parent
        status=d.relative_to(ROOT).parts[0]
        if status=='completed':
            assert not grading_error(d),d
            status='解题成功' if m['gt_passed'] else '未解出'
        if status=='running':
            status='运行中'
        else:
            for name,digest in m.get('sha256',{}).items():
                assert hashlib.sha256((d/name).read_bytes()).hexdigest()==digest,name
        if status=='incomplete':
            status='用户停止' if m.get('attempt_exit_code')==130 and m['model'] in matrix.get('skip_models',[]) else '中止 · '+reason(d,m)
        runs.append((d,m,status))
    rows[2]+=' · '+limits_label(runs)
    if current:
        rows[2]+=' · 批次 '+current
        rows[4]=rows[4].replace('每个组合','每个平台的每个组合')
    if tasks:
        rows[4]=rows[4].replace('每个平台的每个组合','每道题')
        rows[6]='| 题号 '+rows[6]
        rows[7]='|---'+rows[7]
    jobs = campaign_jobs(matrix) if current else list(dict.fromkeys(
        (None,m['agent_cli'],m['model']) for _,m,_ in runs))
    for index,(platform,agent,model) in enumerate(jobs):
        prefix=f'| {tasks[index]} ' if tasks else ''
        matching=[r for r in runs if r[1]['model']==model and r[1]['agent_cli']==agent
                  and (not platform or r[1]['platform']==platform)
                  and (not tasks or r[1]['instance_id']==tasks[index])]
        if not matching and model in matrix.get('skip_models',[]):
            rows.append(prefix+f'| {agent} | {model} | {platform} | 用户跳过 |'+' — |'*8)
            continue
        if not matching:
            rows.append(prefix+f'| {agent} | {model} | {platform or "—"} | 待运行 |'+' — |'*8)
            continue
        d,m,status=matching[-1]
        def counts(k):
            return '/'.join(str(m[k][v]) for v in ['pass','fail','unexecuted']) if k in m else '—'
        def stage(k):
            v=m.get('stages',{}).get(k)
            return f"{v['seconds']:.1f} ({v['percent']:.1f}%)" if v else '—'
        usage=m.get('usage',{})
        inputs=usage.get('input_tokens',usage.get('prompt_tokens','—'))
        outputs=usage.get('output_tokens',usage.get('completion_tokens','—'))
        rows.append(prefix+'| '+' | '.join(map(str,[m['agent'],model,m['platform'],status,counts('f2p'),counts('p2p'),
            stage('preparation'),stage('agent'),stage('grading_and_cleanup'),m.get('total_seconds','—'),
            f'{inputs} / {outputs}',m.get('sandbox_cost_usd','—')]))+' |')
    rows+=['','## 全部尝试','','| 组合 | 状态 | 资源清理 | 证据 |','|---|---|---|---|']
    totals={}
    for d,m,status in runs:
        if m.get('sandbox_cost_usd') is not None:
            totals[m['platform']]=totals.get(m['platform'],0)+m['sandbox_cost_usd']
        files=[('配置','metadata.json'),('准备','setup.log')]
        if m.get('harbor'):
            files.extend([('任务','task.toml'),('离线测试','offline-pytest.log'),
                          ('探测前断网检查','network-probe.json'),('解题前断网检查','network-agent.json')])
        files.extend([('运行','solve.log'),('调用','api.jsonl'),('轨迹','agent.jsonl'),
                      ('mini 原始轨迹','agent.traj.json'),('补丁','agent.patch'),('测试','tests.log'),('评分','results.json')])
        links=' · '.join(f'[{label}]({(d/f).relative_to(ROOT)})' for label,f in files if (d/f).exists())
        name=m['instance_id']+' · ' if tasks else ''
        rows.append(f"| {name}{m['platform']} · {m['agent_cli']} · {m['model']} | {status} | {m.get('cleanup','—')} | {links} |")
    rows+=['','全部已记录尝试的实例费用合计（含中止）为 '+', '.join(f'{k} ${v:.5f}' for k,v in totals.items())+'。']
    report_text='\n'.join(rows)+'\n'
    atomic(destination,report_text)
    print(destination)

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--platform',choices=['daytona','e2b','docker'])
    report(parser.parse_args().platform)
