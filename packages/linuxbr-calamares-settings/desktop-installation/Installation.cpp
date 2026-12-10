// SPDX-License-Identifier: GPL-3.0-or-later

#include "Branding.h"
#include "GlobalStorage.h"
#include "Job.h"
#include "JobQueue.h"
#include "Preflight.h"
#include "ViewManager.h"
#include "modulesystem/ModuleManager.h"
#include "modulesystem/RequirementsModel.h"
#include "utils/PluginFactory.h"
#include "utils/Dirs.h"
#include "viewpages/ViewStep.h"

#include <QAction>
#include <QCheckBox>
#include <QComboBox>
#include <QCoreApplication>
#include <QFrame>
#include <QGridLayout>
#include <QHBoxLayout>
#include <QJsonDocument>
#include <QLabel>
#include <QPainter>
#include <QPalette>
#include <QPlainTextEdit>
#include <QPointer>
#include <QProcess>
#include <QPushButton>
#include <QRadialGradient>
#include <QRegularExpression>
#include <QScreen>
#include <QStackedWidget>
#include <QToolBar>
#include <QVBoxLayout>

namespace
{
constexpr int RecoveryRequested = 64;
constexpr int SeparateHomeRequested = 65;
constexpr int SharedVolumeRequested = 66;

bool separateHomeMode()
{
    return Calamares::isAppDataDirOverridden()
        && Calamares::appDataDir().dirName() == QStringLiteral("linuxbr-separate-home");
}

QJsonDocument installerDisks()
{
    QProcess probe;
    probe.start(QStringLiteral("/usr/bin/python3"), {
        QStringLiteral("/usr/lib/linuxbr-installer/preflight.py"), QStringLiteral("disk-identities")});
    if (!probe.waitForStarted(2000))
        return {};
    if (!probe.waitForFinished(6500))
    {
        probe.kill();
        probe.waitForFinished(1000);
        return {};
    }
    if (probe.exitStatus() != QProcess::NormalExit || probe.exitCode() != 0)
        return {};
    return QJsonDocument::fromJson(probe.readAllStandardOutput());
}

class ConfirmInstallDisks final : public Calamares::Job
{
public:
    ConfirmInstallDisks(const QJsonDocument& baseline, bool splitErase, const QString& device)
        : before(baseline), requireSplitSize(splitErase), splitDisk(device) {}

    QString prettyName() const override { return QStringLiteral("Conferir os discos da instalação"); }

    Calamares::JobResult exec() override
    {
        const auto current = installerDisks();
        if (!before.isArray() || !current.isArray() || before.array().isEmpty())
            return Calamares::JobResult::error(
                QStringLiteral("A identificação dos discos não pôde ser confirmada."),
                QStringLiteral("Nenhuma partição foi gravada. Abra o instalador novamente e confirme o disco no resumo."));
        if (before != current)
            return Calamares::JobResult::error(
                QStringLiteral("Os discos mudaram desde que o instalador foi aberto."),
                QStringLiteral("Uma unidade foi adicionada, removida, substituída ou mudou de capacidade. "
                               "Abra o instalador novamente para verificar o disco e confirmar o destino atualizado."));
        if (requireSplitSize)
        {
            const QJsonArray disks = current.array();
            for (const auto& value : disks)
            {
                const QJsonObject disk = value.toObject();
                if (disk.value("path").toString() == splitDisk
                    && disk.value("size").toInteger() >= 40LL * 1024 * 1024 * 1024)
                    return Calamares::JobResult::ok();
            }
            return Calamares::JobResult::error(
                QStringLiteral("O layout com arquivos pessoais separados precisa de 40 GiB no disco escolhido."),
                QStringLiteral("Abra o instalador novamente. Escolha outro disco ou o layout com sistema e arquivos juntos."));
        }
        return Calamares::JobResult::ok();
    }

private:
    const QJsonDocument before;
    const bool requireSplitSize;
    const QString splitDisk;
};

QString eraseDisk(const QJsonDocument& baseline)
{
    const QRegularExpression path(QStringLiteral("<strong>(/dev/[A-Za-z0-9._/+:-]+)</strong>"));
    QStringList candidates;
    for (const auto* step : Calamares::ViewManager::instance()->viewSteps())
    {
        if (!step->inherits("PartitionViewStep"))
            continue;
        for (const auto& job : step->jobs())
        {
            if (job->inherits("CreatePartitionTableJob"))
            {
                const auto match = path.match(job->prettyDescription());
                if (match.hasMatch())
                    candidates.append(match.captured(1));
            }
        }
    }
    candidates.removeDuplicates();
    if (candidates.size() != 1)
        return {};
    for (const auto& value : baseline.array())
    {
        if (value.toObject().value("path").toString() == candidates.first())
            return candidates.first();
    }
    return {};
}

class InstallerIllustration final : public QWidget
{
public:
    explicit InstallerIllustration(const QPixmap& mark, QWidget* parent) : QWidget(parent), logo(mark) {}

protected:
    void paintEvent(QPaintEvent*) override
    {
        QPainter painter(this);
        painter.setRenderHints(QPainter::Antialiasing | QPainter::SmoothPixmapTransform);
        const qreal radius = qMin(width(), height()) * 0.34;
        painter.translate(width() / 2.0, height() / 2.0);

        painter.save();
        painter.rotate(-28);
        painter.setPen(QPen(QColor("#c3bee9"), 1.4));
        painter.drawEllipse(QPointF(), radius * 1.33, radius * 0.82);
        painter.rotate(32);
        painter.drawEllipse(QPointF(), radius * 1.27, radius * 0.9);
        painter.restore();

        QRadialGradient fill(QPointF(-radius * 0.35, -radius * 0.4), radius * 1.55);
        fill.setColorAt(0, QColor("#fcfbff"));
        fill.setColorAt(0.52, QColor("#dcd8f4"));
        fill.setColorAt(1, QColor("#9690d9"));
        painter.setPen(Qt::NoPen);
        painter.setBrush(fill);
        painter.drawEllipse(QPointF(), radius, radius);

        const qreal logoSize = radius * 1.26;
        painter.drawPixmap(QRectF(-logoSize / 2, -logoSize / 2, logoSize, logoSize), logo, logo.rect());
        painter.setBrush(QColor("#8edb91"));
        painter.drawEllipse(QPointF(-radius * 1.18, radius * 0.48), 5, 5);
        painter.setBrush(QColor("#e4df91"));
        painter.drawEllipse(QPointF(radius * 1.18, -radius * 0.43), 4, 4);
    }

private:
    QPixmap logo;
};

QLabel* heading(const QString& text, int extraPoints, QWidget* parent)
{
    auto* label = new QLabel(text, parent);
    auto font = label->font();
    font.setPointSize(font.pointSize() + extraPoints);
    font.setBold(true);
    label->setFont(font);
    label->setWordWrap(true);
    return label;
}

void prepareWindow(Calamares::ViewManager* manager)
{
    auto* central = manager->centralWidget();
    auto* window = central->window();
    auto* stack = central->findChild<QStackedWidget*>("viewManagerStack");
    if (window->objectName() != "mainApp" || !window->layout() || !stack)
        qFatal("A janela do instalador não está disponível.");

    auto* panel = new QFrame(window);
    panel->setObjectName("linuxbrInstallPanel");
    panel->setMaximumSize(1080, 704);
    panel->setSizePolicy(QSizePolicy::Expanding, QSizePolicy::Expanding);
    auto* panelLayout = new QVBoxLayout(panel);
    panelLayout->setContentsMargins(2, 2, 2, 2);
    panelLayout->setSpacing(0);

    const auto* branding = Calamares::Branding::instance();
    auto* titlebar = new QWidget(panel);
    auto* header = new QHBoxLayout(titlebar);
    header->setContentsMargins(22, 10, 12, 4);
    header->setSpacing(9);
    auto* titleIcon = new QLabel(titlebar);
    titleIcon->setPixmap(branding->image(Calamares::Branding::ProductLogo, QSize(18, 18)));
    header->addWidget(titleIcon);
    auto* title = new QLabel(QStringLiteral("Instalação do %1").arg(branding->productName()), titlebar);
    title->setObjectName("linuxbrInstallTitle");
    header->addWidget(title);
    header->addStretch(1);
    auto* close = new QPushButton(QStringLiteral("×"), titlebar);
    close->setObjectName("linuxbrInstallClose");
    close->setAccessibleName(QStringLiteral("Fechar instalador"));
    close->setFixedSize(38, 34);
    close->setAutoDefault(false);
    header->addWidget(close);
    panelLayout->addWidget(titlebar);

    auto* content = new QStackedWidget(panel);
    panelLayout->addWidget(content, 1);
    auto* body = new QWidget(content);
    auto* bodyLayout = new QVBoxLayout(body);
    bodyLayout->setContentsMargins(22, 16, 22, 14);
    auto* native = new QWidget(body);
    native->setObjectName("linuxbrInstallNative");
    native->setLayout(window->layout());
    bodyLayout->addWidget(native);
    content->addWidget(body);

    auto* opening = new QWidget(content);
    auto* openingLayout = new QVBoxLayout(opening);
    openingLayout->setContentsMargins(22, 1, 22, 20);
    openingLayout->setSpacing(18);
    auto* columns = new QHBoxLayout;
    columns->setSpacing(34);
    openingLayout->addLayout(columns, 1);

    auto* artwork = new QWidget(opening);
    artwork->setObjectName("linuxbrInstallArtwork");
    auto* artLayout = new QVBoxLayout(artwork);
    artLayout->setContentsMargins(20, 18, 20, 20);
    auto* identity = new QHBoxLayout;
    identity->setSpacing(9);
    auto* logo = new QLabel(artwork);
    logo->setPixmap(branding->image(Calamares::Branding::ProductLogo, QSize(22, 22)));
    identity->addWidget(logo);
    auto* name = new QLabel(branding->productName(), artwork);
    name->setObjectName("linuxbrInstallBrand");
    identity->addWidget(name, 1);
    artLayout->addLayout(identity);
    artLayout->addWidget(new InstallerIllustration(
        branding->image(Calamares::Branding::ProductLogo, QSize(192, 192)), artwork), 1);
    columns->addWidget(artwork, 2);

    auto* details = new QWidget(opening);
    auto* detailsLayout = new QVBoxLayout(details);
    detailsLayout->setContentsMargins(0, 42, 10, 0);
    detailsLayout->setSpacing(11);
    auto* openingTitle = new QLabel(QStringLiteral("Instale o %1").arg(branding->productName()), details);
    openingTitle->setObjectName("linuxbrInstallName");
    openingTitle->setWordWrap(true);
    detailsLayout->addWidget(openingTitle);
    auto* description = new QLabel(QStringLiteral("Confira os termos e escolha o disco em que deseja instalar o sistema."), details);
    description->setObjectName("linuxbrInstallDescription");
    description->setWordWrap(true);
    detailsLayout->addWidget(description);
    detailsLayout->addSpacing(17);

    auto* languageLabel = new QLabel(QStringLiteral("&Idioma da instalação"), details);
    languageLabel->setObjectName("linuxbrInstallLanguageLabel");
    auto* language = new QComboBox(details);
    language->setObjectName("linuxbrInstallLanguage");
    language->setAccessibleName(QStringLiteral("Idioma da instalação"));
    language->setMinimumHeight(44);
    language->setMinimumContentsLength(16);
    language->setSizeAdjustPolicy(QComboBox::AdjustToMinimumContentsLengthWithIcon);
    languageLabel->setBuddy(language);
    languageLabel->hide();
    language->hide();
    detailsLayout->addWidget(languageLabel);
    detailsLayout->addWidget(language);

    auto* storageLabel = new QLabel(QStringLiteral("Organização do &disco"), details);
    storageLabel->setObjectName("linuxbrInstallLanguageLabel");
    auto* storage = new QComboBox(details);
    storage->setObjectName("linuxbrInstallStorage");
    storage->setMinimumHeight(44);
    storage->addItems({QStringLiteral("Sistema e arquivos juntos"),
                       QStringLiteral("Sistema e arquivos em partições separadas")});
    const bool separateHome = separateHomeMode();
    storage->setCurrentIndex(separateHome ? 1 : 0);
    storageLabel->setBuddy(storage);
    detailsLayout->addWidget(storageLabel);
    detailsLayout->addWidget(storage);
    auto* storageHelp = new QLabel(details);
    storageHelp->setWordWrap(true);
    detailsLayout->addWidget(storageHelp);
    const auto explainStorage = [=] {
        storageHelp->setText(storage->currentIndex() == 1
            ? QStringLiteral("Em Formatar o disco, o assistente reserva pelo menos 24 GiB para o sistema. Requer um disco de 40 GiB. Para usar discos distintos, escolha Particionamento manual.")
            : QStringLiteral("A instalação guiada usa uma partição para o sistema e sua pasta pessoal. Escolha Particionamento manual para distribuir pastas entre discos.") );
    };
    QObject::connect(storage, &QComboBox::currentIndexChanged, storageHelp, explainStorage);
    explainStorage();

    auto* warnings = new QLabel(details);
    warnings->setObjectName("linuxbrInstallWarnings");
    warnings->setTextFormat(Qt::PlainText);
    warnings->setWordWrap(true);
    detailsLayout->addWidget(warnings);
    warnings->hide();
    detailsLayout->addStretch(1);
    columns->addWidget(details, 3);

    auto* footer = new QHBoxLayout;
    footer->setSpacing(12);
    auto* start = new QPushButton(QStringLiteral("&Instalar agora"), opening);
    start->setObjectName("linuxbrInstallStart");
    start->setMinimumSize(152, 44);
    start->setAutoDefault(false);
    start->setDefault(true);
    auto* repair = new QPushButton(QStringLiteral("&Reparar o computador"), opening);
    repair->setObjectName("linuxbrInstallRepair");
    repair->setCursor(Qt::PointingHandCursor);
    repair->setAutoDefault(false);
    repair->setMinimumHeight(44);
    footer->addWidget(repair);
    footer->addStretch();
    footer->addWidget(start);
    openingLayout->addLayout(footer);
    content->addWidget(opening);

    auto* outer = new QGridLayout(window);
    outer->setContentsMargins(16, 16, 16, 16);
    outer->addWidget(panel, 0, 0);
    outer->setColumnStretch(0, 1);
    outer->setRowStretch(0, 1);

    auto palette = window->palette();
    palette.setColor(QPalette::Window, QColor("#fafbf6"));
    palette.setColor(QPalette::WindowText, QColor("#182026"));
    palette.setColor(QPalette::Text, QColor("#182026"));
    palette.setColor(QPalette::Base, QColor("#ffffff"));
    palette.setColor(QPalette::AlternateBase, QColor("#eff0e8"));
    palette.setColor(QPalette::Highlight, QColor("#514783"));
    palette.setColor(QPalette::HighlightedText, QColor("#ffffff"));
    window->setPalette(palette);
    window->setStyleSheet(window->styleSheet() + QStringLiteral(R"(
        #mainApp { background: qradialgradient(cx:0.24, cy:0.04, radius:1.08, fx:0.24, fy:0.04,
            stop:0 #edf4f8, stop:0.54 #dfe1f2, stop:1 #cac9ed); }
        #linuxbrInstallPanel { background: #fafbf6; border: 1px solid #d5d7dd; border-radius: 20px; }
        #linuxbrInstallArtwork { background: #eeeef8; border-radius: 14px; }
        #linuxbrInstallTitle, #linuxbrInstallBrand { color: #182026; font-size: 16px; font-weight: 650; }
        #linuxbrInstallName { color: #182026; font-size: 32px; font-weight: 700; }
        #linuxbrInstallDescription { color: #405057; font-size: 15px; }
        #linuxbrInstallLanguageLabel { color: #202b32; font-weight: 600; }
        #linuxbrInstallWarnings { color: #4e421f; background: #f5f0d9;
            border: 1px solid #d1c790; border-radius: 7px; padding: 8px 11px; }
        #linuxbrInstallClose { color: #405057; font-size: 22px; background: transparent;
            border: 1px solid transparent; border-radius: 7px; }
        #linuxbrInstallClose:hover { color: #852f3b; background: #f6e9e9; }
        #linuxbrInstallClose:pressed { background: #f0dadd; }
        #linuxbrInstallClose:focus, #linuxbrInstallRepair:focus { border-color: #514783; }
        #linuxbrInstallClose:disabled { color: #727b80; background: transparent; }
        #linuxbrInstallRepair { color: #514783; background: transparent;
            border: 1px solid transparent; border-radius: 7px; padding: 0 10px; }
        #linuxbrInstallRepair:hover { color: #413a6f; background: #eeecf7; text-decoration: underline; }
        #linuxbrInstallLanguage, #linuxbrInstallStorage, #linuxbrInstallNative QComboBox,
        #linuxbrInstallNative QLineEdit, #linuxbrInstallNative QPlainTextEdit {
            color: #182026; background: #ffffff; border: 1px solid #65727a; border-radius: 7px; padding: 4px 9px; }
        #linuxbrInstallLanguage QAbstractItemView, #linuxbrInstallStorage QAbstractItemView, #linuxbrInstallNative QComboBox QAbstractItemView {
            color: #182026; background: #ffffff; selection-background-color: #514783; selection-color: #ffffff; }
        #linuxbrInstallNative QPushButton, #linuxbrInstallNative QToolButton {
            color: #182026; background: #eff0e8; min-height: 27px; padding: 4px 11px;
            border: 1px solid #65727a; border-radius: 7px; }
        #linuxbrInstallNative QPushButton:hover, #linuxbrInstallNative QToolButton:hover { background: #e8e9f2; }
        #linuxbrInstallNative QPushButton:pressed, #linuxbrInstallNative QToolButton:pressed { background: #dcddeb; }
        #linuxbrInstallStart, #linuxbrInstallNative #view-button-next {
            color: #182026; background: #e4df91; border: 1px solid #405057; border-radius: 8px;
            padding: 5px 16px; font-weight: 650; }
        #linuxbrInstallStart:hover, #linuxbrInstallNative #view-button-next:hover { background: #efeba7; }
        #linuxbrInstallStart:pressed, #linuxbrInstallNative #view-button-next:pressed { background: #d6ce78; }
        #linuxbrInstallStart:focus, #linuxbrInstallLanguage:focus, #linuxbrInstallStorage:focus,
        #linuxbrInstallNative QPushButton:focus, #linuxbrInstallNative #view-button-next:focus,
        #linuxbrInstallNative QComboBox:focus, #linuxbrInstallNative QLineEdit:focus,
        #linuxbrInstallNative QPlainTextEdit:focus, #linuxbrInstallNative QToolButton:focus {
            border: 2px solid #514783; }
        #linuxbrInstallNative QPushButton:disabled, #linuxbrInstallNative #view-button-next:disabled {
            color: #5f686a; background: #eceee7; border: 1px solid #bdc4be; }
        #linuxbrInstallNative QTabWidget::pane { background: #ffffff; border: 1px solid #c7ccc5; border-radius: 6px; }
        #linuxbrInstallNative QTabBar::tab { color: #405057; background: #eff0e8;
            margin-right: 3px; padding: 7px 12px; border-radius: 5px 5px 0 0; }
        #linuxbrInstallNative QTabBar::tab:selected { color: #182026; background: #e5e2f5; font-weight: 600; }
        #linuxbrInstallNative QTabBar::tab:focus { border: 1px solid #514783; }
        #linuxbrInstallNative QProgressBar { color: #182026; background: #eff0e8;
            border: 1px solid #65727a; border-radius: 5px; text-align: center; }
        #linuxbrInstallNative QProgressBar::chunk { background: #8edb91; border-radius: 4px; }
    )"));
    window->setWindowFlag(Qt::FramelessWindowHint);
    window->setWindowState(Qt::WindowFullScreen);

    const auto syncClose = [manager, close] {
        const auto steps = manager->viewSteps();
        bool writingCommitted = false;
        for (int index = 0; index <= manager->currentStepIndex() && index < steps.size(); ++index)
            writingCommitted |= steps.at(index)->inherits("Calamares::ExecutionViewStep");
        close->setEnabled(!writingCommitted && manager->quitEnabled());
        close->setToolTip(writingCommitted ? QStringLiteral("A instalação já foi confirmada")
                                           : QStringLiteral("Fechar o instalador"));
    };
    const auto syncView = [=] {
        auto* step = manager->currentStep();
        const bool welcome = step && step->inherits("WelcomeViewStep");
        if (welcome && language->isHidden())
        {
            auto* original = step->widget()->findChild<QComboBox*>(QStringLiteral("languageWidget"));
            if (original)
            {
                language->setModel(original->model());
                language->setCurrentIndex(original->currentIndex());
                QObject::connect(language, &QComboBox::currentIndexChanged, original, &QComboBox::setCurrentIndex);
                QObject::connect(original, &QComboBox::currentIndexChanged, language, &QComboBox::setCurrentIndex);
                languageLabel->show();
                language->show();
            }
        }
        // Leave Calamares's diagnostics visible whenever its welcome checks block continuation.
        const bool showOpening = welcome && step->isNextEnabled();
        if (showOpening)
        {
            const auto* requirements = Calamares::ModuleManager::instance()->requirementsModel();
            QStringList messages;
            for (int row = 0; row < requirements->count(); ++row)
            {
                const auto index = requirements->index(row);
                if (!index.data(Calamares::RequirementsModel::Satisfied).toBool())
                    messages.append(index.data(Calamares::RequirementsModel::NegatedText).toString());
            }
            warnings->setText(messages.join(QLatin1Char('\n')));
            warnings->setVisible(!messages.isEmpty());
        }
        QWidget* next = showOpening ? opening : body;
        const auto screen = window->screen()->geometry().size();
        titleIcon->setVisible(!showOpening);
        title->setVisible(!showOpening);
        panel->setMaximumSize(showOpening ? QSize(qMin(960, screen.width() - 64),
                                                    qMin(572, screen.height() - 76))
                                          : QSize(1080, 704));
        if (content->currentWidget() != next)
        {
            content->setCurrentWidget(next);
            if (showOpening)
                start->setFocus();
        }
        if (step && step->inherits("Calamares::ExecutionViewStep"))
        {
            for (auto* toolbar : step->widget()->findChildren<QToolBar*>())
            {
                for (auto* action : toolbar->actions())
                {
                    if (action->text() == QStringLiteral("Toggle log"))
                        action->setText(QStringLiteral("Exibir ou ocultar registro"));
                }
            }
        }
    };
    QObject::connect(start, &QPushButton::clicked, manager, [=] {
        const auto* step = manager->currentStep();
        if (step && step->inherits("WelcomeViewStep") && step->isNextEnabled())
        {
            const bool selectedSeparate = storage->currentIndex() == 1;
            if (selectedSeparate == separateHome)
                manager->next();
            else
                QCoreApplication::exit(selectedSeparate ? SeparateHomeRequested : SharedVolumeRequested);
        }
    });
    // The Live launcher brings up recovery as the desktop user after restoring its environment.
    QObject::connect(repair, &QPushButton::clicked, opening, [manager] {
        const auto* step = manager->currentStep();
        if (step && step->inherits("WelcomeViewStep"))
            QCoreApplication::exit(RecoveryRequested);
    });
    QObject::connect(stack, &QStackedWidget::currentChanged, close, syncClose);
    QObject::connect(manager, &Calamares::ViewManager::quitEnabledChanged, close, syncClose);
    QObject::connect(manager, &Calamares::ViewManager::currentStepChanged, close, syncClose);
    QObject::connect(close, &QPushButton::clicked, manager, &Calamares::ViewManager::quit);
    QObject::connect(manager, &Calamares::ViewManager::currentStepChanged, panel, syncView);
    QObject::connect(manager, &Calamares::ViewManager::nextEnabledChanged, panel, syncView);
    QObject::connect(window->screen(), &QScreen::geometryChanged, panel, syncView);
    syncClose();
}
}

class PLUGINDLLEXPORT InstallationViewStep final : public Calamares::ViewStep
{
    Q_OBJECT

public:
    explicit InstallationViewStep(QObject* parent = nullptr)
        : Calamares::ViewStep(parent)
        , pages(new QStackedWidget)
        , disksAtStartup(installerDisks())
    {
        prepareWindow(Calamares::ViewManager::instance());
        auto* page = new QWidget(pages);
        auto* layout = new QVBoxLayout(page);
        layout->addWidget(heading(QStringLiteral("Termos da instalação"), 5, page));

        auto* terms = new QPlainTextEdit(page);
        terms->setAccessibleName(QStringLiteral("Termos da instalação"));
        terms->setReadOnly(true);
        auto termsFont = terms->font();
        termsFont.setPointSize(qMax(11, termsFont.pointSize()));
        terms->setFont(termsFont);
        terms->document()->setDocumentMargin(14);
        terms->setPlainText(QStringLiteral(
            "O Linux BR reúne programas distribuídos sob suas respectivas licenças. "
            "Os textos e avisos dos componentes instalados podem ser consultados em /usr/share/doc.\n\n"
            "Confira o modelo e a capacidade do disco na próxima etapa. A tela de resumo lista "
            "os volumes que serão criados, formatados ou preservados. A gravação começa após a confirmação final.\n\n"
            "A instalação prepara os arquivos do sistema. Depois do primeiro reinício, "
            "a configuração inicial orienta a escolha do teclado, da rede e da conta de acesso."));
        layout->addWidget(terms, 1);
        accepted = new QCheckBox(QStringLiteral("Li e aceito as condições da instalação"), page);
        layout->addWidget(accepted);
        connect(accepted, &QCheckBox::toggled, this, &Calamares::ViewStep::nextStatusChanged);
        pages->addWidget(page);
        preflight = new PreflightPage([this] { emit nextStatusChanged(isNextEnabled()); }, pages);
        pages->addWidget(preflight);
    }

    ~InstallationViewStep() override
    {
        if (pages && !pages->parent())
            delete pages;
    }

    QString prettyName() const override { return QStringLiteral("Termos e verificação"); }
    QWidget* widget() override { return pages; }
    bool isNextEnabled() const override { return isAtBeginning() ? accepted->isChecked() : preflight->ready(); }
    bool isBackEnabled() const override { return true; }
    bool isAtBeginning() const override { return pages->currentIndex() == 0; }
    bool isAtEnd() const override { return pages->currentIndex() == 1; }
    Calamares::JobList jobs() const override
    {
        const auto* state = Calamares::JobQueue::instance()->globalStorage();
        const bool splitErase = separateHomeMode()
            && state->value("partitionChoices").toMap().value("install").toString() == QStringLiteral("erase");
        return {Calamares::job_ptr(new ConfirmInstallDisks(disksAtStartup, splitErase,
                                                         splitErase ? eraseDisk(disksAtStartup) : QString()))};
    }

    void onActivate() override { preflight->scan(); }
    void onLeave() override
    {
        Calamares::JobQueue::instance()->globalStorage()->insert(
            QStringLiteral("linuxbrLiveChecks"),
            QString::fromUtf8(QJsonDocument(preflight->liveChecks()).toJson(QJsonDocument::Compact)));
    }
    void next() override
    {
        if (accepted->isChecked())
            pages->setCurrentWidget(preflight);
    }
    void back() override { pages->setCurrentIndex(0); }

private:
    QPointer<QStackedWidget> pages;
    QCheckBox* accepted;
    PreflightPage* preflight;
    const QJsonDocument disksAtStartup;
};

CALAMARES_PLUGIN_FACTORY_DECLARATION(InstallationViewStepFactory)
CALAMARES_PLUGIN_FACTORY_DEFINITION(InstallationViewStepFactory, registerPlugin<InstallationViewStep>();)

#include "Installation.moc"
