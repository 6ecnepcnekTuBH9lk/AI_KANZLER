import { ArrowRightOutlined, FolderOpenOutlined } from "@ant-design/icons";
import { Button, Card } from "antd";
import { PageHeader } from "../app/PageHeader";
import { OpenModuleButton } from "../app/OpenModuleButton";
import {
  entryModules,
  moduleEntryHref,
  departments,
  type ModuleId,
} from "../config/modules";
import { projects } from "../config/projectRoadmap";
import { Operations } from "./Operations";
import { MissingConnectionSettings } from "./ConnectionSettings";

export function HomePage({
  lastJobs,
}: {
  lastJobs: Partial<Record<ModuleId, string>>;
}) {
  return (
    <>
      <PageHeader
        title="Рабочее пространство"
        description="Инструменты анализа и автоматизации процессов KANZLER"
      />
      <MissingConnectionSettings />
      <section className="home-section" aria-labelledby="available-tools">
        <h2 id="available-tools" tabIndex={-1}>
          Доступные инструменты
        </h2>
        <div className="module-grid">
          {entryModules.map((module) => (
            <Card key={module.id} className="module-card">
              <div className="module-icon" aria-hidden="true">
                <module.icon />
              </div>
              <div className="module-department">{module.department}</div>
              <h3>{module.title}</h3>
              <p>{module.description}</p>
              <OpenModuleButton
                href={moduleEntryHref(module, lastJobs[module.id])}
                label={`Открыть: ${module.title}`}
              />
            </Card>
          ))}
        </div>
      </section>
      <section className="home-section" aria-labelledby="recent-title">
        <div className="section-heading">
          <h2 id="recent-title">Последние операции</h2>
          <a href="#/history">
            Вся история <ArrowRightOutlined />
          </a>
        </div>
        <Card className="operations-card">
          <Operations limit={6} />
        </Card>
      </section>
      <section className="home-section" aria-labelledby="development-title">
        <h2 id="development-title">Развитие платформы</h2>
        <Card>
          <div className="development">
            <div className="module-icon" aria-hidden="true">
              <FolderOpenOutlined />
            </div>
            <div>
              <h3>Каталог проектов</h3>
              <p>
                {projects.length} инициатив руководства по {departments.length}{" "}
                направлениям
              </p>
            </div>
            <Button href="#/projects">
              В каталог <ArrowRightOutlined />
            </Button>
          </div>
        </Card>
      </section>
    </>
  );
}
