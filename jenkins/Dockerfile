# Jenkins controller with everything the Kavora pipeline needs:
# docker CLI (talks to the host daemon), kubectl, Ansible + kubernetes.core.
FROM jenkins/jenkins:lts-jdk17

USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-venv curl git jq \
 && rm -rf /var/lib/apt/lists/*

# Docker CLI + buildx plugin (the daemon is the host's, via the mounted socket)
COPY --from=docker:27-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker:27-cli /usr/local/libexec/docker/cli-plugins/docker-buildx /usr/local/libexec/docker/cli-plugins/docker-buildx

ARG KUBECTL_VERSION=v1.31.4
RUN curl -fsSLo /usr/local/bin/kubectl "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/amd64/kubectl" \
 && chmod +x /usr/local/bin/kubectl

# Ansible in an isolated virtualenv, plus the Kubernetes collection
ENV ANSIBLE_COLLECTIONS_PATH=/usr/share/ansible/collections
RUN python3 -m venv /opt/ansible \
 && /opt/ansible/bin/pip install --no-cache-dir "ansible-core==2.17.7" "kubernetes==31.0.0" \
 && ln -s /opt/ansible/bin/ansible /opt/ansible/bin/ansible-playbook /opt/ansible/bin/ansible-galaxy /usr/local/bin/ \
 && ansible-galaxy collection install "kubernetes.core:==5.0.0" -p /usr/share/ansible/collections

# Plugins + Configuration-as-Code (admin user, Docker Hub credential, pipeline job)
COPY plugins.txt /usr/share/jenkins/ref/plugins.txt
RUN jenkins-plugin-cli --plugin-file /usr/share/jenkins/ref/plugins.txt
COPY casc.yaml /var/jenkins_casc/casc.yaml
ENV CASC_JENKINS_CONFIG=/var/jenkins_casc/casc.yaml \
    JAVA_OPTS="-Djenkins.install.runSetupWizard=false -Xmx512m -Dhudson.plugins.git.GitSCM.ALLOW_LOCAL_CHECKOUT=true"
