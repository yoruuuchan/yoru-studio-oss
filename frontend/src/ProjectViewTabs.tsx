import { navigate } from './router';

interface Props {
  motherId: number;
  active: 'details' | 'graph';
}

function ProjectViewTabs({ motherId, active }: Props) {
  return (
    <nav className="project-view-tabs" aria-label="项目视图">
      <button
        type="button"
        className={`project-view-tab${active === 'details' ? ' active' : ''}`}
        aria-current={active === 'details' ? 'page' : undefined}
        onClick={() => navigate(`#/projects/${motherId}`)}
      >
        详情
      </button>
      <button
        type="button"
        className={`project-view-tab${active === 'graph' ? ' active' : ''}`}
        aria-current={active === 'graph' ? 'page' : undefined}
        onClick={() => navigate(`#/projects/${motherId}/graph`)}
      >
        图谱
      </button>
    </nav>
  );
}

export default ProjectViewTabs;
