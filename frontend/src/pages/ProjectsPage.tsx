import { useState } from "react";
import { Card, Empty, Input, Select, Tag } from "antd";
import { PageHeader } from "../app/PageHeader";
import { departments, modules, moduleEntryHref } from "../config/modules";
import {
  projects,
  projectPriorities,
  projectStatuses,
} from "../config/projectRoadmap";
import { projectRowSizes } from "./projectLayout";

const options = (values: readonly string[]) =>
  values.map((value) => ({ value, label: value }));
const priorityTones = {
  "Очень высокий": "wine",
  Высокий: "amber",
  Средний: "slate",
  Низкий: "neutral",
};
const catalog = projects.map((project) => {
  const module = modules.find((entry) => entry.id === project.moduleId);
  return {
    ...project,
    module,
    displayName:
      module?.title ??
      project.name.charAt(0).toLocaleUpperCase("ru") + project.name.slice(1),
    displayType: project.projectType.replace(/^(?:1\/2|[123])\.\s+/, ""),
  };
});

export function ProjectsPage() {
  const [query, setQuery] = useState("");
  const [department, setDepartment] = useState<string>();
  const [priority, setPriority] = useState<string>();
  const [status, setStatus] = useState<string>();
  const search = query.trim().toLocaleLowerCase("ru");
  const matching = catalog.filter(
    (project) =>
      (!department || project.department === department) &&
      (!priority || project.priority === priority) &&
      (!status || project.status === status) &&
      [project.displayName, project.name].some((name) =>
        name.toLocaleLowerCase("ru").includes(search),
      ),
  );
  return (
    <>
      <PageHeader
        title="Каталог проектов"
        description={`${projects.length} инициатив руководства по ${departments.length} направлениям`}
      />
      <Card className="catalog-filters">
        <div className="catalog-controls">
          <Input.Search
            allowClear
            placeholder="Название инициативы"
            aria-label="Поиск по названию"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <Select
            virtual={false}
            allowClear
            placeholder="Подразделение"
            aria-label="Подразделение"
            options={options(departments)}
            value={department}
            onChange={setDepartment}
          />
          <Select
            virtual={false}
            allowClear
            placeholder="Приоритет"
            aria-label="Приоритет"
            options={options(projectPriorities)}
            value={priority}
            onChange={setPriority}
          />
          <Select
            virtual={false}
            allowClear
            placeholder="Статус проекта"
            aria-label="Статус проекта"
            options={options(projectStatuses)}
            value={status}
            onChange={setStatus}
          />
        </div>
        <p className="filter-count" role="status">
          Найдено {matching.length} из {projects.length}
        </p>
      </Card>
      {matching.length === 0 && (
        <Card>
          <Empty description="Нет инициатив по выбранным фильтрам" />
        </Card>
      )}
      {departments.map((name) => {
        const items = matching.filter((project) => project.department === name);
        if (!items.length) return null;
        const rowSizes = projectRowSizes(items.length).flatMap((size) =>
          Array<number>(size).fill(size),
        );
        return (
          <section key={name} className="catalog-section" aria-label={name}>
            <h2>
              {name} <span className="section-count">{items.length}</span>
            </h2>
            <div className="project-grid">
              {items.map((project, index) => {
                const { module } = project;
                return (
                  <Card
                    key={project.id}
                    className={`project-card project-row-of-${rowSizes[index]}`}
                  >
                    <div className="project-card-tags">
                      <Tag
                        className={`project-priority-tag ${priorityTones[project.priority]}`}
                      >
                        {project.priority}
                      </Tag>
                      <Tag
                        color={
                          project.status === "Частично реализован"
                            ? "processing"
                            : module
                              ? "success"
                              : "default"
                        }
                      >
                        {project.status}
                      </Tag>
                    </div>
                    <h3>{project.displayName}</h3>
                    <p className="project-type">{project.displayType}</p>
                    <p>{project.description}</p>
                    {module && (
                      <a
                        href={moduleEntryHref(module)}
                        className="project-module-link"
                      >
                        <module.icon aria-hidden="true" />
                        Открыть «{module.title}»
                      </a>
                    )}
                  </Card>
                );
              })}
            </div>
          </section>
        );
      })}
    </>
  );
}
