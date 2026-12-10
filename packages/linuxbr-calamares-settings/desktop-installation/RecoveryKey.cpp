// SPDX-License-Identifier: GPL-3.0-or-later

#include "GlobalStorage.h"
#include "Job.h"
#include "JobQueue.h"
#include "utils/PluginFactory.h"
#include "viewpages/ViewStep.h"

#include <QFormLayout>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLabel>
#include <QLineEdit>
#include <QPointer>
#include <QProcess>
#include <QRandomGenerator>
#include <QRegularExpression>
#include <QVBoxLayout>

namespace
{
QString generateKey()
{
    constexpr char alphabet[] = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ";
    QString key;
    for (int index = 0; index < 32; ++index)
    {
        if (index && index % 4 == 0)
            key += QLatin1Char('-');
        key += QLatin1Char(alphabet[QRandomGenerator::system()->bounded(int(sizeof(alphabet)) - 1)]);
    }
    return key;
}

QString normalized(const QString& key)
{
    QString value = key.toUpper();
    return value.remove(QRegularExpression(QStringLiteral("[\\s-]")));
}

class RegisterRecoveryKey final : public Calamares::Job
{
public:
    explicit RegisterRecoveryKey(const QString& key) : recoveryKey(key) {}

    QString prettyName() const override { return QStringLiteral("Registrar a chave de recuperação do disco"); }

    Calamares::JobResult exec() override
    {
        if (recoveryKey.isEmpty())
            return error();
        auto* storage = Calamares::JobQueue::instance()->globalStorage();
        QJsonArray volumes;
        for (const auto& volume : storage->value("partitions").toList())
        {
            const auto part = volume.toMap();
            if (part.value("claimed").toBool() && part.contains("luksMapperName"))
            {
                volumes.append(QJsonObject{{"device", part.value("device").toString()},
                                           {"password", part.value("luksPassphrase").toString()},
                                           {"uuid", part.value("luksUuid").toString()}});
            }
        }
        if (volumes.isEmpty())
            return error();
        QProcess setup;
        setup.start(QStringLiteral("/usr/bin/python3"), {QStringLiteral("/usr/lib/linuxbr-installer/recovery_key.py")});
        if (!setup.waitForStarted(2000))
            return error();
        auto request = QJsonDocument(QJsonObject{{"recovery_key", recoveryKey}, {"volumes", volumes}})
                           .toJson(QJsonDocument::Compact);
        const auto queued = setup.write(request);
        const auto length = request.size();
        request.fill('\0');
        setup.closeWriteChannel();
        if (queued != length || !setup.waitForFinished(360000))
        {
            setup.kill();
            setup.waitForFinished(1000);
            return error();
        }
        return setup.exitStatus() == QProcess::NormalExit && setup.exitCode() == 0
            ? Calamares::JobResult::ok() : error();
    }

private:
    static Calamares::JobResult error()
    {
        return Calamares::JobResult::error(QStringLiteral("Não foi possível confirmar a chave de recuperação do disco."),
            QStringLiteral("A instalação foi interrompida. A senha de criptografia escolhida na etapa anterior continua válida."));
    }
    const QString recoveryKey;
};
}

class RecoveryKeyViewStep final : public Calamares::ViewStep
{
    Q_OBJECT
public:
    explicit RecoveryKeyViewStep(QObject* parent = nullptr) : Calamares::ViewStep(parent), page(new QWidget)
    {
        auto* layout = new QVBoxLayout(page);
        auto* title = new QLabel(QStringLiteral("Criptografia e recuperação"), page);
        auto font = title->font();
        font.setPointSizeF(font.pointSizeF() + 5);
        font.setBold(true);
        title->setFont(font);
        layout->addWidget(title);
        description = new QLabel(page);
        description->setWordWrap(true);
        layout->addWidget(description);
        fields = new QWidget(page);
        auto* form = new QFormLayout(fields);
        shown = new QLineEdit(fields);
        shown->setReadOnly(true);
        shown->setAccessibleName(QStringLiteral("Chave de recuperação"));
        typed = new QLineEdit(fields);
        typed->setMaxLength(48);
        typed->setEchoMode(QLineEdit::EchoMode::Password);
        form->addRow(QStringLiteral("Chave de rec&uperação"), shown);
        form->addRow(QStringLiteral("Digite a &chave"), typed);
        layout->addWidget(fields);
        layout->addStretch();
        connect(typed, &QLineEdit::textChanged, this, [this] { emit nextStatusChanged(isNextEnabled()); });
    }

    ~RecoveryKeyViewStep() override
    {
        if (page && !page->parent())
            delete page;
    }
    QWidget* widget() override { return page; }
    QString prettyName() const override { return QStringLiteral("Criptografia e recuperação"); }
    bool isAtBeginning() const override { return true; }
    bool isAtEnd() const override { return true; }
    bool isBackEnabled() const override { return true; }
    bool isNextEnabled() const override { return !encrypted || normalized(typed->text()) == normalized(key); }

    void onActivate() override
    {
        auto* state = Calamares::JobQueue::instance()->globalStorage();
        const auto mode = state->value("partitionChoices").toMap().value("install").toString();
        encrypted = mode == QStringLiteral("erase") && !state->value("luksPassphrase").toString().isEmpty();
        if (encrypted && key.isEmpty())
            key = generateKey();
        if (!encrypted)
        {
            key.clear();
            typed->clear();
        }
        shown->setText(key);
        fields->setVisible(encrypted);
        description->setText(encrypted
            ? QStringLiteral("Guarde a chave fora do disco de instalação. Se esquecer a senha do disco, digite a chave com os hífens para desbloquear. Confirme a chave abaixo antes de prosseguir.")
            : QStringLiteral("Para criar uma chave de recuperação, volte e selecione Formatar o disco e Criptografar sistema. O resumo a seguir mostra as alterações planejadas."));
        emit nextStatusChanged(isNextEnabled());
    }

    QString prettyStatus() const override
    {
        return encrypted ? QStringLiteral("Chave de recuperação conferida. A instalação testará a chave nos novos volumes criptografados.")
                         : QString();
    }

    Calamares::JobList jobs() const override
    {
        if (!encrypted)
            return {};
        return {Calamares::job_ptr(new RegisterRecoveryKey(isNextEnabled() ? key : QString()))};
    }

private:
    QPointer<QWidget> page;
    QWidget* fields;
    QLabel* description;
    QLineEdit* shown;
    QLineEdit* typed;
    QString key;
    bool encrypted = false;
};

CALAMARES_PLUGIN_FACTORY_DECLARATION(RecoveryKeyFactory)
CALAMARES_PLUGIN_FACTORY_DEFINITION(RecoveryKeyFactory, registerPlugin<RecoveryKeyViewStep>();)

#include "RecoveryKey.moc"
