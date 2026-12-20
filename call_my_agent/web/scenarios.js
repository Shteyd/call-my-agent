export const agents = [
  {
    name: 'Codex', number: '1', icon: 'code',
    lines: [
      'Все тесты прошли. Обновить демо сейчас или подождать до утра?',
      'Сборка готова. Нажми один, чтобы посмотреть отчёт, или два, чтобы отложить проверку.',
      'Нашёл ошибку в форме входа. В какой ветке подготовить исправление?',
    ],
  },
  {
    name: 'Ассистент', number: '2', icon: 'calendar',
    lines: [
      'Завтра освободилось время в десять утра и в три часа дня. Когда назначить встречу?',
      'До созвона осталось пятнадцать минут. Что добавить в повестку?',
      'Мне перезвонить через пять минут или через полчаса?',
    ],
  },
  {
    name: 'Редактор', number: '3', icon: 'pen',
    lines: [
      'Черновик статьи готов. Прислать весь текст или короткое резюме?',
      'Есть место для одного примера в начале статьи. О чём рассказать?',
      'Нажми один для короткого заголовка или два для подробного.',
    ],
  },
];

export function setupScenarios() {
  const selector = document.querySelector('#agent');
  const prompt = document.querySelector('#prompt');
  let example = 0;

  function count() {
    document.querySelector('#counter').textContent = prompt.value.length + ' / ' + prompt.maxLength;
    prompt.setCustomValidity('');
  }

  function show() {
    const agent = agents[selector.selectedIndex];
    document.querySelector('#agent-label').textContent = agent.name;
    document.querySelector('#avatar').setAttribute('href', '/icons.svg#' + agent.icon);
    document.querySelector('#extension').textContent = 'Линия ' + agent.number;
    prompt.value = agent.lines[example];
    count();
  }

  for (const agent of agents) {
    selector.add(new Option(agent.name + ' · ' + agent.number, agent.number));
  }
  prompt.oninput = count;
  selector.onchange = () => { example = 0; show(); };
  document.querySelector('#shuffle').onclick = () => {
    example = (example + 1) % agents[selector.selectedIndex].lines.length;
    show();
  };
  show();

  return () => {
    const agent = agents[selector.selectedIndex];
    return {agent: agent.name, number: agent.number, question: prompt.value.trim()};
  };
}
